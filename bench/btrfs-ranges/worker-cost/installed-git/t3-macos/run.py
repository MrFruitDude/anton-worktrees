#!/usr/bin/env python3
"""Run packaged T3 with stock or cached checkout routes in disposable APFS profiles."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(next(p for p in (HERE, *HERE.parents) if (p / "t3_large_linux.py").is_file())))
from t3_builtin_cache import apfs_stream
from t3_large_linux import NODE_RPC, PersistentRpc
from thread_open import port, service, wait

GIT = "/opt/homebrew/bin/git"
NODE = "/opt/homebrew/bin/node"
PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin"
ORDERS = (("builtin", "rc6", "rc7"), ("rc7", "rc6", "builtin"))
HASHES = {
    "fixture": "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8",
    "rc6": "4f5c9e9b3db6989b51876364089aa2eade1ae00cbc077d85f79c645854027366",
    "rc7": "31dbeef801aa1f0a1a1b18d10987219854b671eb39f156a536daf79aca0726e1",
}
NIGHTLIES = {
    "7e5f388e297a4027cb5c14480216a38ee57b5008440fa0ac8dd043d436b9b42d": "0.1.14-nightly.20261129.5452",
    "75bb5a684f4b9c116100d1f71fb7f6eebe353262b1fbf2d92645fdd2c955bc4b": "0.1.14-nightly.20261130.5465",
}


def verify_inputs(args):
    digests = {name: sha(getattr(args, name)) for name in HASHES}
    assert digests == HASHES
    digests["t3"] = sha(args.t3)
    args.server_version = NIGHTLIES[digests["t3"]]
    return digests


LAUNCHCTL = """#!/bin/sh
case "$1" in
  print) test -f "$HOME/loaded" && cat "$HOME/loaded" || { echo 'Could not find service' >&2; exit 113; } ;;
  bootstrap) test -f "$3" && printf ' path = %s\n' "$3" > "$HOME/loaded" ;;
  *) exit 82 ;;
esac
"""


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run(*command, env=None, **kwargs):
    return subprocess.check_output(command, env=env, **kwargs)


def stamp():
    return time.perf_counter_ns()


def since(start):
    return (stamp() - start) / 1e6


def native(env, repo, *args):
    return run(GIT, "-C", repo, *args, env=env)


def fixture(args, root, env):
    repo = root / "fixture"
    native(env, root, "init", "-q", "-b", "main", repo)
    native(env, repo, "fetch", "-q", args.fixture, "refs/heads/main")
    source = native(env, repo, "rev-parse", "FETCH_HEAD^{tree}").decode().strip()
    assert source == "b9fd7825cf27b09c946322d8f54d52884813154b"
    candidates = []
    for row in native(env, repo, "ls-tree", "-r", "-z", "-l", "FETCH_HEAD").split(b"\0"):
        if not row:
            continue
        header, name = row.split(b"\t", 1)
        mode, kind, oid, size = header.split()
        if kind == b"blob" and name.endswith((b".ts", b".tsx")) and mode == b"100644":
            candidates.append((int(size), name.decode(), oid.decode()))
    chosen = sorted(candidates, key=lambda row: (-row[0], row[1]))[:8]
    assert len(chosen) == 8
    for size, name, oid in chosen:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(native(env, repo, "cat-file", "blob", oid))
        assert target.stat().st_size == size
    native(env, repo, "add", "--all")
    native(env, repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
           "commit", "-qm", "Pinned T3 public source subset")
    # Keep the source fixture limited to eight tracked files and their own reachable objects.
    native(env, repo, "reflog", "expire", "--expire=now", "--all")
    (repo / ".git/FETCH_HEAD").unlink()
    native(env, repo, "gc", "--prune=now")
    expected = {name: sha(repo / name) for _, name, _ in chosen}
    return repo, expected, [dict(path=name, bytes=size, git_oid=oid, sha256=expected[name])
                            for size, name, oid in chosen]


def trial(args, tmp, rpc_path, arm, block, position, after_first_status=None):
    home, profile, state = (tmp / name for name in ("home", "profile", "anton"))
    home.mkdir()
    env = {
        "HOME": str(home), "ZDOTDIR": str(home), "T3CODE_HOME": str(profile),
        "STRATA_HOME": str(state), "STRATA_TRACE": str(tmp / "trace"),
        "PATH": PATH, "LC_ALL": "C", "DO_NOT_TRACK": "1", "SHELL": "/bin/zsh",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        **{key: str(tmp / key.lower()) for key in (
            "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME")},
    }
    if after_first_status:
        # Trace through disposable Git config so the Anton adapter remains eligible.
        config = home / ".gitconfig"
        env["GIT_CONFIG_GLOBAL"] = str(config)
        run(GIT, "config", "--file", config, "trace2.eventTarget", str(tmp / "git-trace.jsonl"), env=env)
    repo, expected, chosen = fixture(args, tmp, env)
    head = native(env, repo, "rev-parse", "HEAD").decode().strip()
    index_bytes = native(env, repo, "ls-files", "--stage", "-z")
    builtin = arm == "builtin"
    launchctl_stub = False
    managed = arm in {"rc6", "rc7"}
    if managed:
        standalone = getattr(args, arm)
        tools = tmp / "stubs"
        tools.mkdir()
        launcher = tools / "launchctl"
        launcher.write_text(LAUNCHCTL)
        launcher.chmod(0o755)
        run(standalone, "install", env={**env, "PATH": f"{tools}:{PATH}"}, cwd=repo)
        launchctl_stub = (home / "loaded").is_file()
        assert launchctl_stub
        adapter = state / "bin/git"
        installed_cli = home / ".local/bin/strata-worktrees"
        assert adapter.samefile(installed_cli) and not adapter.samefile(standalone)
        env["PATH"] = f"{adapter.parent}:{PATH}"
        assert run(adapter, "--version", env=env) == run(GIT, "--version", env=env)
    (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")
    server_port = port()
    url = f"http://127.0.0.1:{server_port}"
    command = [args.t3, "--host", "127.0.0.1", "--port", str(server_port),
               "--base-dir", profile, "--no-browser", "--auto-bootstrap-project-from-cwd",
               "--log-level", "error"]

    def published():
        if builtin:
            return sorted(p.parent / "files" for p in (profile / "caches/worktree-checkouts").glob("*/*/directories")
                          if (p.parent / "index").is_file())
        return sorted(p.parent / "tree" for p in (state / "seeds").rglob("index.sha256"))

    def requests():
        return [dict(ref=row["ref"], native_git_is_homebrew=Path(row["git"]).samefile(GIT))
                for path in (state / "seeds").rglob("requested.json")
                if (row := json.loads(path.read_text()))]

    def hits():
        trace = tmp / "trace"
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    trees, rows = [], []
    warm = None
    with service(command, tmp / "server.log", repo, env) as proc:
        descriptor = wait(url + "/.well-known/t3/environment", proc)
        assert descriptor["serverVersion"] == args.server_version
        assert descriptor["capabilities"]["fastWorktreeCheckout"] is True
        token = run(args.t3, "auth", "session", "issue", "--base-dir", profile,
                    "--scope", "source-control:write", "--scope", "filesystem:read",
                    "--scope", "orchestration:read", "--scope", "settings:write",
                    "--ttl", "15m", "--token-only", env=env).decode().strip()
        rpc = PersistentRpc(NODE, server_port, token, env, rpc_path)
        try:
            assert rpc.request("server.getSettings", {})[0]["fastWorktreeCheckout"] is False
            if builtin:
                rpc.request("server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})
            assert rpc.request("server.getSettings", {})[0]["fastWorktreeCheckout"] is builtin
            for i in range(4):
                branch = f"bench-{i}"
                prior = published()
                assert len(prior) == int(i > 0 and arm != "stock")
                trace_before = hits()
                args_rpc = dict(cwd=str(repo), refName="main", newRefName=branch, path=None)
                start = stamp()
                data, rpc_ms, outer_ms = rpc.request("vcs.createWorktree", args_rpc)
                rpc_return_utc_ns = time.time_ns()
                tree = Path(data["worktree"]["path"])
                before_status = stamp()
                status = native(env, tree, "--no-optional-locks", "status", "--porcelain=v1", "-uall")
                first_status_ms, total_ms = since(before_status), since(start)
                assert not status and tree.resolve(strict=True).is_relative_to(profile) and tree not in trees
                if after_first_status and i > 0:
                    after_first_status(tmp, env, tree, arm, block, i, rpc_return_utc_ns)
                trees.append(tree)
                assert native(env, tree, "rev-parse", "HEAD").decode().strip() == head
                assert native(env, tree, "branch", "--show-current").decode().strip() == branch
                assert native(env, tree, "ls-files", "--stage", "-z") == index_bytes
                assert {name: sha(tree / name) for name in expected} == expected
                assert all((tree / name).stat().st_mode & 0o777 == 0o644 for name in expected)
                copied = sum(any(apfs_stream(tree / name)[0] == apfs_stream(p / name)[0] for p in prior)
                             for name in expected)
                assert copied == (len(expected) if i > 0 and (builtin or arm == "rc7") else 0)
                assert hits() - trace_before == int(i > 0 and arm == "rc7")
                rows.append(dict(branch=branch, rpc_ms=rpc_ms, outer_rpc_ms=outer_ms,
                                 first_status_ms=first_status_ms, create_and_status_ms=total_ms,
                                 rpc_return_utc_ns=rpc_return_utc_ns, prior_cache_roots=len(prior),
                                 seed_hits=hits()-trace_before, files_shared_with_prior_cache=copied,
                                 queued_misses=requests(), index_manifest_and_clean_verified=True))
                if i == 0:
                    assert not requests(), "cold control issued a maintenance request"
                    started = stamp()
                    if builtin:
                        deadline = time.monotonic() + 8
                        while not published() and time.monotonic() < deadline:
                            time.sleep(0.02)
                        warm = dict(kind="built-in post-cold cache readiness", wait_ms=since(started))
                    elif managed:
                        run(standalone, "register", repo, env=env, cwd=repo)
                        registered = since(started)
                        warm_start = stamp()
                        report = run(standalone, "warm", env=env, cwd=repo)
                        warm = dict(kind="downloaded standalone", registration_ms=registered,
                                    warm_ms=since(warm_start),
                                    output=[json.loads(line) for line in report.splitlines()])
                        assert warm["output"] == [{"warm": True}]
                    assert len(published()) == int(arm != "stock")
        finally:
            rpc.close()

    # Use an older timestamp second for this independent edit isolation check.
    edited = trees[-1]
    name = max(expected, key=lambda path: (edited / path).stat().st_size)
    target = edited / name
    initial = target.stat()
    while time.time_ns() // 10**9 <= initial.st_mtime_ns // 10**9:
        time.sleep(0.01)
    with target.open("r+b") as handle:
        first = handle.read(1)
        handle.seek(0)
        handle.write(bytes([first[0] ^ 1]))
    os.utime(target, ns=(initial.st_atime_ns, initial.st_mtime_ns))
    assert target.stat().st_size == initial.st_size and target.stat().st_mtime_ns == initial.st_mtime_ns
    status = native(env, edited, "--no-optional-locks", "status", "--porcelain=v1").decode()
    assert status == f" M {name}\n" and sha(target) != expected[name]
    peers = [repo, *trees[:-1], *published()]
    assert all(sha(peer / name) == expected[name] for peer in peers)
    native(env, edited, "restore", "--", name)
    assert sha(target) == expected[name] and not native(env, edited, "status", "--porcelain=v1")
    if managed:
        run(installed_cli, "clear-seeds", env=env, cwd=repo)
    return dict(arm=arm, block=block, position=position, fast_worktree_checkout=builtin,
                launchctl_stub_used=launchctl_stub, fixture_head=head, fixture=chosen, warm=warm,
                creates=rows, edit=dict(path=name, exact_mtime_restored=True,
                    same_size=True, unstaged_status=status.rstrip("\n"),
                    source_siblings_cache_unchanged=len(peers),
                    age_at_edit_probe_ms=(time.time_ns()-initial.st_mtime_ns)/1e6))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "rc6", "rc7", "fixture", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--include-stock", action="store_true")
    args = parser.parse_args()
    args.output = args.output.resolve()
    for name in ("t3", "rc6", "rc7", "fixture", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    assert platform.system() == "Darwin" and platform.machine() == "arm64"
    partition = run("/bin/df", "-P", args.scratch).decode().splitlines()[-1].split()[0]
    assert "APFS" in run("/usr/sbin/diskutil", "info", partition).decode()
    digests = verify_inputs(args)
    arms = ("stock", *ORDERS[0]) if args.include_stock else ORDERS[0]
    orders = (arms, tuple(reversed(arms)))
    versions = {name: run(getattr(args, name), "--version").decode().strip() for name in ("t3", "rc6", "rc7")}
    info = dict(status="RUNNING", filesystem="APFS", model=run("/usr/sbin/sysctl", "-n", "hw.model").decode().strip(),
                platform=platform.machine(), macos=run("sw_vers").decode().splitlines(),
                versions=versions, git=run(GIT, "--version").decode().strip(),
                node=run(NODE, "--version").decode().strip(), sha256=digests, orders=orders, profiles=[])

    def save():
        out = args.output.with_suffix(".tmp")
        out.write_text(json.dumps(info, indent=2) + "\n")
        out.replace(args.output)

    # Packaged provider discovery can still be exiting when a profile stops.
    # Keep all profiles under one private run root and remove it after readback.
    scratch = Path(tempfile.mkdtemp(dir=args.scratch, prefix="matrix-"))
    rpc_path = scratch / "rpc.mjs"
    rpc_path.write_text(NODE_RPC)
    save()
    for block, order in enumerate(orders, 1):
        for position, arm in enumerate(order, 1):
            inner = Path(tempfile.mkdtemp(dir=scratch, prefix=f"block{block}-{arm}-"))
            info["profiles"].append(trial(args, inner, rpc_path, arm, block, position))
            save()
            print(block, arm, flush=True)
    info["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
