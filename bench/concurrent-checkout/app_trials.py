"""Send simultaneous linked-worktree requests to a private packaged T3 server."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import shlex
import tempfile
import threading
import time
from t3_large_linux import (
    make_env,
    make_fixture,
    manifest,
    output,
    PersistentRpc,
    NODE_RPC,
    trace_hits,
)
from thread_open import port, service, wait
from reader_trials import data_bytes


def run(a, root, arm):
    state = root / "state"
    profile = root / "profile"
    repo = root / "fixture"
    env = make_env(root, str(a.git), state)
    fixture = make_fixture(repo, 32, 1048576, env)
    binary = a.old if arm == "exclusive" else a.new
    trees = []
    seed = None
    try:
        if arm != "stock":
            output(binary, "register", repo, env=env)
            warmed = output(binary, "warm", env=env)
            assert any(json.loads(l).get("warm") for l in warmed.splitlines())
            (m,) = state.rglob("index.sha256")
            seed = m.parent / "tree"
            shim = root / "shim"
            shim.mkdir()
            if a.parent_study:
                # Scope the parent directory to this disposable T3 profile. All contenders
                # pay for their prepare step within the real RPC request.
                parent = shlex.quote(str(profile / "worktrees/fixture"))
                hooks = ()
                if arm == "shared-parent":
                    hooks = (
                        'case " $* " in',
                        f'  *" worktree add "*) [ -d {parent} ] || /usr/bin/mkdir -p -- {parent} || exit 1;;',
                        "esac",
                    )
                wrapper = shim / "git"
                wrapper.write_text(
                    "\n".join(
                        (
                            "#!/bin/sh",
                            *hooks,
                            f'exec {shlex.quote(str(binary))} dispatch {shlex.quote(str(a.git))} "$@"',
                            "",
                        )
                    )
                )
                wrapper.chmod(0o700)
            else:
                (shim / "git").symlink_to(binary)
            env["PATH"] = str(shim) + ":" + env["PATH"]
        env["SHELL"] = "/bin/bash"
        (root / "home/.bash_profile").write_text(
            "export PATH=" + shlex.quote(env["PATH"]) + "\n"
        )
        script = root / "rpc.mjs"
        script.write_text(NODE_RPC)
        number = port()
        url = f"http://127.0.0.1:{number}"
        command = [
            a.t3,
            "--host",
            "127.0.0.1",
            "--port",
            str(number),
            "--base-dir",
            profile,
            "--no-browser",
            "--auto-bootstrap-project-from-cwd",
            "--log-level",
            "error",
        ]
        rows = []
        with service(command, root / "server.log", repo, env) as proc:
            desc = wait(url + "/.well-known/t3/environment", proc)
            token = output(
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
                "--scope",
                "orchestration:read",
                "--scope",
                "settings:write",
                "--ttl",
                "15m",
                "--token-only",
                env=env,
            )
            with ExitStack() as stack:
                sockets = []
                for _ in range(4):
                    sock = PersistentRpc(a.node, number, token, env, script)
                    sockets.append(sock)
                    stack.callback(sock.close)
                settings = sockets[0].request("server.getSettings", {})[0]
                for wave in range(2):
                    gate = threading.Barrier(5)
                    trace = Path(env["STRATA_TRACE"])
                    before = trace_hits(trace)

                    def create(i):
                        branch = f"agent-{wave}-{i}"
                        gate.wait(timeout=20)
                        resp, ms, _ = sockets[i].request(
                            "vcs.createWorktree",
                            dict(
                                cwd=str(repo),
                                refName="main",
                                newRefName=branch,
                                path=None,
                            ),
                        )
                        return (
                            Path(resp["worktree"]["path"]).resolve(strict=True),
                            ms,
                            branch,
                        )

                    with ThreadPoolExecutor(4) as pool:
                        tasks = [pool.submit(create, i) for i in range(4)]
                        start = time.monotonic_ns()
                        gate.wait()
                        results = [f.result() for f in tasks]
                        elapsed = (time.monotonic_ns() - start) / 1e6
                    count = trace_hits(trace) - before
                    baseline = [repo, *trees] + ([seed] if seed else [])
                    names = [f"blob-{i:02}.bin" for i in range(32)]
                    trees += [p for p, _, _ in results]
                    added = data_bytes(
                        baseline + [p for p, _, _ in results], names
                    ) - data_bytes(baseline, names)
                    for p, _, branch in results:
                        assert (
                            p.parent == (profile / "worktrees/fixture").resolve()
                            and output(
                                a.git, "-C", p, "branch", "--show-current", env=env
                            )
                            == branch
                        )
                        assert (
                            output(a.git, "-C", p, "rev-parse", "HEAD", env=env)
                            == fixture["head"]
                        )
                        assert (
                            output(a.git, "-C", p, "status", "--porcelain", env=env)
                            == ""
                        )
                        assert manifest(p, env) == fixture["fixture_sha256"]
                    rows.append(
                        dict(
                            wave=wave + 1,
                            wall_ms=elapsed,
                            rpc_ms=[ms for _, ms, _ in results],
                            seed_hits=count,
                            added_payload_bytes=added,
                        )
                    )
        first = trees[0] / "blob-00.bin"
        original = first.read_bytes()
        first.write_bytes(b"independent")
        assert (
            output(a.git, "-C", trees[0], "status", "--porcelain", env=env).strip()
            == "M blob-00.bin"
        )
        assert all(
            (t / "blob-00.bin").read_bytes() == original for t in [repo, *trees[1:]]
        )
        return dict(
            arm=arm,
            waves=rows,
            checked=len(trees),
            fixture_sha256=fixture["fixture_sha256"],
            default_cache=settings.get("fastWorktreeCheckout"),
            advertised_cache=desc.get("capabilities", {}).get("fastWorktreeCheckout"),
        )
    finally:
        if arm != "stock":
            output(binary, "clear-seeds", env=env)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("scratch", "git", "node", "old", "new", "t3", "out"):
        p.add_argument("--" + k, type=Path, required=True)
    p.add_argument("--parent-study", action="store_true")
    args = p.parse_args()
    data = dict(
        status="RUNNING",
        binaries={
            k: hashlib.sha256(getattr(args, k).read_bytes()).hexdigest()
            for k in ("t3", "git", "old", "new")
        },
        runs=[],
    )
    order = (
        ("stock", "shared", "shared-parent")
        if args.parent_study
        else ("stock", "exclusive", "shared")
    )
    for arms in (order, order[::-1]):
        for arm in arms:
            with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
                row = run(args, Path(tmp).resolve(), arm)
            data["runs"].append(row)
            print(arm, row["waves"], flush=True)
            args.out.write_text(json.dumps(data, indent=2) + "\n")
    data["status"] = "COMPLETE"
    args.out.write_text(json.dumps(data, indent=2) + "\n")
