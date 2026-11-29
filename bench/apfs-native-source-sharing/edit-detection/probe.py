"""Check unmodified packaged T3 on a disposable APFS volume with native Git."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

from t3_builtin_cache import BENCH, apfs_stream, port, service, wait
from device_io import apfs

TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
T3 = "d87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe"
PATHS = [
    "apps/desktop/src/app/CodexAuthCallback.test.ts",
    "apps/desktop/src/preview/DesktopBrowserHost.test.ts",
]


def command(args, env):
    return subprocess.check_output(args, env=env, timeout=120)


def entry(git, cwd, path, env):
    raw = command([git, "-C", cwd, "ls-files", "--debug", "--", path], env).decode()
    fields = re.findall(r"^  ([cm]time): (\d+):(\d+)$", raw, re.M)
    assert len(fields) == 2
    return {kind + "_ns": int(sec) * 10**9 + int(nano) for kind, sec, nano in fields}


def run_profile(a, root, base, rows, profile_id):
    home = base / "home"
    home.mkdir()
    git = "/opt/homebrew/bin/git"
    profile, repo = root / "profile", root / "repo"
    env = dict(
        HOME=str(home),
        ZDOTDIR=str(home),
        PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        SHELL="/bin/zsh",
        LANG="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        DO_NOT_TRACK="1",
        T3CODE_HOME=str(profile),
    )
    for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[key] = str(home / key.lower())
    command([git, "clone", "-q", "--no-local", a.fixture, repo], env)
    assert command([git, "-C", repo, "rev-parse", "HEAD^{tree}"], env).decode().strip() == TREE
    if a.anton:
        state, trace, shim = root / "state", base / "trace", base / "shim"
        env.update(STRATA_HOME=str(state), STRATA_TRACE=str(trace))
        command([a.anton, "register", repo], env)
        shim.mkdir()
        (shim / "git").symlink_to(a.anton)
        env["PATH"] = str(shim) + ":" + env["PATH"]
    (home / ".zprofile").write_text("export PATH='" + env["PATH"] + "'\n")
    originals = [(repo / p).read_bytes() for p in PATHS]
    assert len(originals[0]) == 6018 and len(originals[1]) >= 65536
    listener = port()
    token = None

    def rpc(tag, payload):
        inputs = json.dumps(dict(port=listener, token=token, tag=tag, payload=payload)).encode()
        response = json.loads(
            subprocess.check_output([a.node, BENCH / "rpc.mjs"], env=env, input=inputs, timeout=120)
        )
        assert response["_tag"] == "Success", tag
        return response["value"]

    def create(branch):
        reply = rpc(
            "vcs.createWorktree", dict(cwd=str(repo), refName="main", newRefName=branch, path=None)
        )
        path = Path(reply["worktree"]["path"]).resolve(strict=True)
        assert path.parent == profile / "worktrees/repo"
        return path

    server = [
        a.t3,
        "--host",
        "127.0.0.1",
        "--port",
        str(listener),
        "--base-dir",
        profile,
        "--no-browser",
        "--auto-bootstrap-project-from-cwd",
        "--log-level",
        "error",
    ]
    route = not a.anton and (False, True, True, False)[profile_id]
    with service(server, base / "t3.log", repo, env) as proc:
        caps = wait(f"http://127.0.0.1:{listener}/.well-known/t3/environment", proc)["capabilities"]
        assert caps["fastWorktreeCheckout"]
        token = (
            command(
                [
                    a.t3,
                    "auth",
                    "session",
                    "issue",
                    "--scope",
                    "source-control:write",
                    "--scope",
                    "filesystem:read",
                    "--scope",
                    "orchestration:read",
                    "--scope",
                    "settings:write",
                    "--ttl",
                    "15m",
                    "--token-only",
                    "--base-dir",
                    profile,
                ],
                env,
            )
            .decode()
            .strip()
        )
        rpc("server.updateSettings", {"patch": {"fastWorktreeCheckout": route}})
        first = create("first")
        cache = profile / "caches/worktree-checkouts"
        payload = None
        if route:
            deadline = time.monotonic() + 60
            while not list(cache.glob("*/*/directories")) and time.monotonic() < deadline:
                time.sleep(0.025)
            (payload,) = [p.parent / "files" for p in cache.glob("*/*/directories")]
            assert (payload.parent / "index").is_file()
        if a.anton:
            assert not trace.exists()
            reports = [json.loads(line) for line in command([a.anton, "warm"], env).splitlines()]
            assert {"warm": True} in reports
            (marker,) = state.glob("seeds/*/rust-v1/*/*/index.sha256")
            payload = marker.parent / "tree"
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] == route
        for phase in range(6):
            # Vary the start phase to sample both sides of the whole-second boundary.
            offset = (phase + 0.5) / 6
            time.sleep((offset - time.time() % 1) % 1)
            wt = create(f"timing-{phase}-{int(route)}")
            files = []
            for p, original in zip(PATHS, originals):
                target = wt / p
                before = target.stat()
                with target.open("r+b") as f:
                    f.write(bytes([original[0] ^ 1]))
                os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
                after = target.stat()
                assert before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
                files.append(
                    dict(
                        path=p,
                        bytes=after.st_size,
                        old_ctime_ns=before.st_ctime_ns,
                        new_ctime_ns=after.st_ctime_ns,
                        mtime_ns=before.st_mtime_ns,
                    )
                )
            workgit = Path((wt / ".git").read_text().strip().removeprefix("gitdir: "))
            assert workgit.is_absolute()
            index = workgit / "index"
            index_time = index.stat().st_mtime_ns
            check_env = dict(env, GIT_OPTIONAL_LOCKS="0")
            status = [git, "-C", wt, "status", "--porcelain=v1", "-z", "--untracked-files=no"]
            actual = command(status, check_env)
            assert index.stat().st_mtime_ns == index_time
            alternate = base / f"alternate-{phase}-{int(route)}"
            fresh = dict(check_env, GIT_INDEX_FILE=str(alternate))
            command([git, "-C", wt, "read-tree", "HEAD"], fresh)
            alt_status = command(status, fresh)
            alternate.unlink()
            expected = {b" M " + os.fsencode(p) for p in PATHS}
            assert set(alt_status.split(b"\0")[:-1]) == expected
            seen = set(actual.split(b"\0")[:-1])
            assert seen <= expected
            for f, original in zip(files, originals):
                p = f["path"]
                f["cached"] = entry(git, wt, p, env)
                f["detected"] = b" M " + os.fsencode(p) in seen
                f["alternate_detected"] = True
                assert (wt / p).read_bytes() == bytes([original[0] ^ 1]) + original[1:]
                assert all(
                    (tree / p).read_bytes() == original
                    for tree in ([first, payload, repo] if payload is not None else [first, repo])
                )
            # Use a third, unedited file to verify the worktree creation route.
            reference = payload if payload is not None else first
            other = next(
                p
                for p in sorted((reference / Path(PATHS[0]).parent).glob("*.ts"))
                if str(p.relative_to(reference)) not in PATHS and p.stat().st_size > 4096
            )
            hit = apfs_stream(wt / other.relative_to(reference))[0] == apfs_stream(other)[0]
            assert route or not list(cache.glob("*/*/directories"))
            assert hit == (payload is not None), (hit, route)
            if a.anton:
                assert trace.read_text().splitlines() == ["seed-hit"] * (phase + 1)
            command([git, "-C", wt, "restore", "--", *PATHS], env)
            assert command(status, check_env) == b""
            rows.append(
                dict(
                    profile=profile_id,
                    phase=phase,
                    cache_hit=hit,
                    index_mtime_ns=index_time,
                    peers_unchanged=True,
                    restored_clean=True,
                    files=files,
                )
            )
            print(
                profile_id,
                phase,
                "cache" if hit else "stock",
                [f["detected"] for f in files],
                flush=True,
            )
            command([git, "-C", repo, "worktree", "remove", wt], env)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("t3", "fixture", "scratch", "output", "node"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--anton", type=Path, help="run the released Anton adapter with T3 caching off")
    a = p.parse_args()
    assert hashlib.sha256(a.t3.read_bytes()).hexdigest() == T3
    data = dict(
        status="RUNNING",
        t3_sha256=T3,
        fixture_tree=TREE,
        git=subprocess.check_output(["/opt/homebrew/bin/git", "--version"], text=True).strip(),
        rows=[],
    )
    if a.anton:
        data["anton_sha256"] = hashlib.sha256(a.anton.read_bytes()).hexdigest()
        assert (
            data["anton_sha256"]
            == "6164b38ee25dfcf8f33a9a74f2a9c31b4414ae3a9cd61a1fc8eb98b3cc312315"
        )
    for profile in range(2 if a.anton else 4):
        with tempfile.TemporaryDirectory(dir=a.scratch) as path:
            base = Path(path).resolve()
            with apfs(base, owners=True) as (root, _, _):
                run_profile(a, root, base, data["rows"], profile)
        a.output.write_text(json.dumps(data, indent=2) + "\n")
    data["status"] = "COMPLETE"
    a.output.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
