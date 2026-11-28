"""Run ordinary and managed trials through an isolated installed T3 server."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import shlex
import sys
import signal
import socket
import platform
import subprocess
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def fixture(repo, count, size, path, integration_fixture=False):
    repo.mkdir()
    home = repo.parent / "fixture-home"
    home.mkdir()
    env = {
        "HOME": str(home),
        "PATH": path,
        "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, env=env)
    rng = random.Random(109)
    for i in range(count):
        p = repo / f"d{i % 32}" / f"f{i}"
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(rng.randbytes(size))
    (repo / "link").symlink_to("d0/f0")

    def git(*args):
        return subprocess.check_output(["git", "-C", repo, *args], env=env)

    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=bench@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )

    if integration_fixture:
        oid = git("rev-parse", "HEAD").decode().strip()
        (repo / ".gitmodules").write_text(
            '[submodule "library"]\n\tpath = library\n\turl = ./offline-fixture\n'
        )
        git("add", ".gitmodules")
        git("update-index", "--add", "--cacheinfo", "160000," + oid + ",library")
        git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=bench@example.invalid",
            "commit",
            "-qm",
            "gitlink",
        )
        git("config", "extensions.worktreeConfig", "true")
        hook = repo / ".git/hooks/post-checkout"
        hook.write_text(
            "#!/bin/sh\nset -eu\ntest -d library\ntest -f d0/f0\n"
            'test "$3" = 1\nprintf \'%s %s\\n\' "$1" "$2" >> "$STRATA_TEST_HOOK_LOG"\n'
        )
        hook.chmod(0o755)


def arm(work, repo, a, managed):
    home = work / "home"
    home.mkdir()
    state = work / "state"
    profile = work / "profile"
    trace = work / "hit.log"
    path = a.path
    env = {
        "HOME": str(home),
        "PATH": path,
        "LANG": "C",
        "DO_NOT_TRACK": "1",
        "STRATA_HOME": str(state),
        "STRATA_TRACE": str(trace),
    }
    hook_log = work / "hook.log"
    if a.integration_fixture:
        env["STRATA_TEST_HOOK_LOG"] = str(hook_log)
    if managed:
        subprocess.run(
            [ROOT / "strata.py", "register", repo],
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        warm = subprocess.check_output([ROOT / "strata.py", "warm"], env=env, text=True)
        if not json.loads(warm)["warm"]:
            raise RuntimeError("seed warm failed")
        env["PATH"] = str(a.shim.resolve()) + os.pathsep + path
    if sys.platform == "darwin":
        # T3 hydrates PATH from a login shell. Configure only this temporary home.
        env.update(SHELL="/bin/zsh", ZDOTDIR=str(home))
        (home / ".zprofile").write_text(
            "export PATH=" + shlex.quote(env["PATH"]) + "\n"
        )
        version_command = [env["SHELL"], "-lc", "git --version"]
    else:
        version_command = ["git", "--version"]
    native_version = subprocess.check_output(
        [a.git, "--version"], env=env, text=True
    ).strip()
    selected_version = subprocess.check_output(
        version_command, env=env, text=True
    ).strip()
    if selected_version != native_version:
        raise RuntimeError(
            "T3 login environment selects a different native Git than seed preparation"
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (work / "server.log").open("wb") as log:
        proc = subprocess.Popen(
            [
                a.t3,
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--base-dir",
                profile,
                "--no-browser",
                "--auto-bootstrap-project-from-cwd",
                "--log-level",
                "error",
            ],
            cwd=repo,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    try:
        for _ in range(250):
            if proc.poll() is not None:
                raise RuntimeError("isolated T3 server exited")
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/.well-known/t3/environment", timeout=1
                ) as r:
                    version = json.load(r)["serverVersion"]
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("isolated T3 server startup timeout")
        token = subprocess.check_output(
            [
                a.t3,
                "auth",
                "session",
                "issue",
                "--base-dir",
                profile,
                "--scope",
                "source-control:write",
                "--scope",
                "filesystem:read",
                "--ttl",
                "15m",
                "--token-only",
            ],
            env=env,
            text=True,
        ).strip()

        def rpc(tag, **payload):
            result = json.loads(
                subprocess.check_output(
                    [a.node, ROOT / "bench/rpc.mjs"],
                    env=env,
                    input=json.dumps(
                        dict(port=port, token=token, tag=tag, payload=payload)
                    ),
                    text=True,
                )
            )
            return result

        times = []
        remove = []
        statuses = []
        reads = []
        trace_hits = 0
        trial_hits = []
        for i in range(a.rounds + 1):
            ref = f"bench-{'managed' if managed else 'stock'}-{i}"
            start = time.perf_counter()
            res = rpc(
                "vcs.createWorktree",
                cwd=str(repo),
                refName="main",
                newRefName=ref,
                path=None,
            )
            if res["_tag"] != "Success":
                raise RuntimeError(str(res))
            times.append(time.perf_counter() - start)
            current_hits = (
                trace.read_text().splitlines().count("seed-hit")
                if trace.exists()
                else 0
            )
            if current_hits not in (trace_hits, trace_hits + 1):
                raise RuntimeError("unexpected number of seed hits for one T3 request")
            trial_hits.append(current_hits > trace_hits)
            trace_hits = current_hits
            wt = Path(res["value"]["worktree"]["path"]).resolve()
            assert profile.resolve() in wt.parents
            if a.integration_fixture:
                head = (
                    subprocess.check_output(
                        [a.git, "-C", wt, "rev-parse", "HEAD"], env=env
                    )
                    .decode()
                    .strip()
                )
                expected = ("0" * len(head) + " " + head + "\n") * (i + 1)
                assert hook_log.read_text() == expected
                assert (wt / "library").is_dir() and not any((wt / "library").iterdir())
            start = time.perf_counter()
            with (wt / "d0/f0").open("rb", buffering=0) as fd:
                first = fd.read(4096)
            reads.append(time.perf_counter() - start)
            assert first == (repo / "d0/f0").read_bytes()[:4096]
            start = time.perf_counter()
            assert not subprocess.check_output(
                ["git", "-C", wt, "status", "--porcelain"], env=env
            )
            statuses.append(time.perf_counter() - start)
            assert (
                subprocess.check_output(
                    ["git", "-C", wt, "branch", "--show-current"], env=env
                )
                .decode()
                .strip()
                == ref
            )
            for file in repo.glob("d*/f*"):
                assert file.read_bytes() == (wt / file.relative_to(repo)).read_bytes()
            assert (wt / "link").is_symlink()
            f = wt / "d0/f0"
            original = (repo / "d0/f0").read_bytes()
            with f.open("r+b") as w:
                w.write(b"private")
            assert (repo / "d0/f0").read_bytes() == original
            assert (
                rpc("vcs.removeWorktree", cwd=str(repo), path=str(wt), force=False)[
                    "_tag"
                ]
                == "Failure"
            )
            start = time.perf_counter()
            res = rpc("vcs.removeWorktree", cwd=str(repo), path=str(wt), force=True)
            if res["_tag"] != "Success":
                raise RuntimeError(str(res))
            remove.append(time.perf_counter() - start)
            assert not wt.exists() and str(wt).encode() not in subprocess.check_output(
                ["git", "-C", repo, "worktree", "list", "--porcelain"], env=env
            )
        return dict(
            version=version,
            git_version=selected_version,
            first_create_seconds=times[0],
            create_seconds=times[1:],
            remove_seconds=remove[1:],
            first_status_seconds=statuses[1:],
            open_and_read_4k_seconds=reads[1:],
            seed_hits=trace_hits,
            first_seed_hit=trial_hits[0],
            measured_seed_hits=trial_hits[1:],
            verified_hook_invocations=len(hook_log.read_text().splitlines())
            if a.integration_fixture
            else None,
        )
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        # Cached immutable snapshots belong exclusively to this fixture.
        if state.exists():
            sys.path.insert(0, str(ROOT))
            import seed

            for p in (state / "seeds").glob("*/*/*/tree"):
                seed._discard(p)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--t3", required=True, type=Path)
    p.add_argument("--node", default=shutil.which("node"))
    p.add_argument("--shim", required=True, type=Path)
    p.add_argument(
        "--git",
        required=True,
        type=Path,
        help="path to the native git executable used by both arms",
    )
    p.add_argument(
        "--integration-fixture",
        action="store_true",
        help="verify a post-checkout hook, empty per-worktree configuration and an uninitialized submodule",
    )
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--files", type=int, default=512)
    p.add_argument("--bytes", type=int, default=131072)
    p.add_argument("--scratch", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    shim = a.shim.resolve()
    path = [
        entry for entry in os.get_exec_path() if Path(entry or ".").resolve() != shim
    ]
    a.git = a.git.absolute()
    if (
        a.git.name != "git"
        or not a.git.is_file()
        or not os.access(a.git, os.X_OK)
        or (shim / "git").is_file()
        and a.git.samefile(shim / "git")
    ):
        p.error("--git must identify a native git executable outside --shim")
    a.path = os.pathsep.join([str(a.git.parent), *path])
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
        base = Path(tmp).resolve()
        repo = base / "project"
        fixture(repo, a.files, a.bytes, a.path, a.integration_fixture)
        results = {}
        for label in ["stock", "managed"]:
            w = base / label
            w.mkdir()
            results[label] = arm(w, repo, a, label == "managed")
        a.output.write_text(
            json.dumps(
                dict(
                    platform=platform.system(),
                    kernel=platform.release(),
                    seed_sha256=hashlib.sha256(
                        (ROOT / "seed.py").read_bytes()
                    ).hexdigest(),
                    files=a.files,
                    bytes_each=a.bytes,
                    trials=a.rounds,
                    **results,
                ),
                indent=2,
            )
            + "\n"
        )
        print(a.output.read_text())
        if not all(results["managed"]["measured_seed_hits"]):
            raise RuntimeError("T3 used native fallback in at least one managed trial")


if __name__ == "__main__":
    main()
