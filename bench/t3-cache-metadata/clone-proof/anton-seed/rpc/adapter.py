"""Helpers used only by the patched, private T3 benchmark profile."""

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GIT = "/opt/homebrew/bin/git"
NORMAL_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def profile_config(a, root, home, env):
    client_file = home / ".gitconfig"
    client_file.write_text(
        "[trace2]\n\teventTarget = "
        + str(root / "events.jsonl")
        + "\n\tenvVars = GIT_INDEX_FILE\n"
    )
    materializer = {**env, "PATH": a.path}
    if a.client_monitor:
        # The off-the-shelf Rust release rejects fsmonitor during seed selection.
        # There are no user settings in these disposable config files.
        private_config = root / "materializer.gitconfig"
        private_config.write_bytes(client_file.read_bytes())
        with client_file.open("a") as stream:
            stream.write("[core]\n\tfsmonitor = true\n")
            if getattr(a, "apfs_device", False):
                # A provider may clone its own repositories in the disposable
                # home. Keep their daemons outside this checkout benchmark.
                ignored = home / "provider.gitconfig"
                ignored.write_text("[core]\n\tfsmonitor = false\n")
                stream.write(f'[includeIf "gitdir:{home}/"]\n\tpath = {ignored}\n')
        materializer["GIT_CONFIG_GLOBAL"] = str(private_config)
    return materializer


def prepare(a, root, shim, env):
    native = root / "release"
    native.mkdir()
    (native / "git").symlink_to(a.rust)
    (shim / "git").unlink()
    helper = HERE / "helper.py"
    env.update(PROOF_EXE=str(a.proof), PYTHONPATH=os.environ["PYTHONPATH"])
    if a.use_direct:
        env["ANTON_BENCH_TOKEN_CLIENT"] = str(a.direct_token)
    # The test setting applies only to commands issued through this disposable adapter.
    # The release handles worktree creation with its usual native-Git settings.
    # A real install would need an explicit user opt-in and native integration.
    if a.inline:
        env["ANTON_BENCH_INLINE"] = "1"
    if a.variant == "service":
        helper = HERE / "service.py"
        a.service = subprocess.Popen(
            [sys.executable, helper, "serve"], env=env, cwd=root, start_new_session=True
        )
        for _ in range(150):
            if (root / "handoff.sock").is_socket():
                break
            if a.service.poll() is not None:
                raise RuntimeError("background adapter exited")
            time.sleep(0.02)
        else:
            raise RuntimeError("background adapter failed to bind")
    script = """#!/bin/sh
case " $* " in
  *" worktree add "*)
    PATH=RELEASE_PATH RELEASE_GIT "$@" || exit $?
    exec PYTHON HELPER post "$@" ;;
esac
exec NATIVE -c core.fsmonitor=true "$@"
"""
    if a.inline:
        script = script.replace(
            "exec PYTHON HELPER post", "exec " + shlex.quote(str(a.notify))
        )
    if a.client_monitor:
        script = script.replace(
            "PATH=RELEASE_PATH RELEASE_GIT",
            "GIT_CONFIG_GLOBAL="
            + shlex.quote(str(root / "materializer.gitconfig"))
            + " PATH=RELEASE_PATH RELEASE_GIT",
        )
    for token, value in [
        ("RELEASE_PATH", str(native) + ":" + NORMAL_PATH),
        ("RELEASE_GIT", native / "git"),
        ("PYTHON", sys.executable),
        ("HELPER", helper),
        ("NATIVE", GIT),
    ]:
        script = script.replace(token, shlex.quote(str(value)))
    (shim / "git").write_text(script)
    (shim / "git").chmod(0o700)
