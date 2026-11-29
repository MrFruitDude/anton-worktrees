"""Start Git's own monitor from outside a disposable packaged T3 process tree."""

import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

GIT = "/opt/homebrew/bin/git"


def prepare(a, root, env):
    root = root.resolve()
    script = Path(__file__).resolve()
    a.service = subprocess.Popen(
        [sys.executable, script, "serve", root],
        cwd=root,
        env=env,
        start_new_session=True,
    )
    for _ in range(150):
        if (root / "resident.sock").is_socket():
            break
        if a.service.poll() is not None:
            raise RuntimeError("monitor worker exited before binding")
        time.sleep(0.02)
    else:
        raise RuntimeError("monitor worker failed to bind")
    shim = root / "shim"
    shim.mkdir()
    git = shim / "git"
    git.write_text(
        "#!/bin/sh\n"
        'case " $* " in\n'
        '  *" update-index -q --refresh --force-write-index "*)\n'
        f"    {shlex.quote(sys.executable)} {shlex.quote(str(script))} start "
        f'{shlex.quote(str(root))} "$PWD" || : ;;\nesac\n'
        f'exec {GIT} "$@"\n'
    )
    git.chmod(0o700)
    env["PATH"] = str(shim) + ":" + a.path


def watch(a, root, env):
    if not a.watcher or not a.client_monitor:
        raise ValueError("watcher experiments require --watcher and --client-monitor")
    a.service = subprocess.Popen(
        [a.watcher, root], cwd=root, env=env, start_new_session=True
    )
    for _ in range(150):
        if (root / "watcher-ready").exists():
            return
        if a.service.poll() is not None:
            raise RuntimeError("worktree watcher exited during setup")
        time.sleep(0.02)
    raise RuntimeError("worktree watcher failed to start")


def serve(root, address):
    parent = root / "profile/worktrees/fixture"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address)
        os.chmod(address, 0o600)
        server.listen(4)
        while True:
            conn, _ = server.accept()
            with conn, conn.makefile("rwb") as wire:
                path = Path(json.loads(wire.readline(8192)))
                if path.parent == parent and path.resolve() == path:
                    config = subprocess.run(
                        [
                            GIT,
                            "-C",
                            path,
                            "config",
                            "--type=bool",
                            "--get",
                            "core.fsmonitor",
                        ],
                        capture_output=True,
                        check=False,
                        timeout=10,
                    )
                    if config.stdout.strip() == b"true":
                        start = time.monotonic_ns()
                        proc = subprocess.run(
                            [GIT, "-C", path, "fsmonitor--daemon", "start"],
                            capture_output=True,
                            check=False,
                            timeout=10,
                        )
                        status = subprocess.run(
                            [GIT, "-C", path, "fsmonitor--daemon", "status"],
                            capture_output=True,
                            check=False,
                            timeout=10,
                        )
                        with (root / "resident.jsonl").open("a") as report:
                            print(
                                json.dumps(
                                    {
                                        "start_exit": proc.returncode,
                                        "running": status.returncode == 0,
                                        "worktree": path.name,
                                        "ms": (time.monotonic_ns() - start) / 1e6,
                                    }
                                ),
                                file=report,
                            )
                wire.write(b"done\n")
                wire.flush()


if __name__ == "__main__":
    profile = Path(sys.argv[2]).resolve()
    sock = str(profile / "resident.sock")
    if sys.argv[1] == "serve":
        serve(profile, sock)
    else:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(15)
            client.connect(sock)
            with client.makefile("rwb") as wire:
                wire.write(json.dumps(sys.argv[3]).encode() + b"\n")
                wire.flush()
                if wire.readline(32) != b"done\n":
                    sys.exit(1)
