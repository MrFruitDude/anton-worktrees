"""Run one real scheduler pass with a private fixture and a disposable unit label."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import uuid


def run(*args, env=None):
    return subprocess.run(args, check=True, env=env, capture_output=True, text=True).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--parent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), STRATA_HOME=str(root / "state"),
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LANG="C")
        repo = root / "repo"
        run("git", "init", "-q", repo, env=env)
        (repo / "tracked").write_bytes(os.urandom(131072))
        run("git", "-C", repo, "add", ".", env=env)
        run("git", "-C", repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "fixture", env=env)
        run("git", "-C", repo, "worktree", "add", "--detach", root / "linked", "HEAD", env=env)
        run(binary, "register", repo, env=env)
        label = "io.github.anton-worktrees.test-" + uuid.uuid4().hex
        keys = ["PATH", "HOME", "STRATA_HOME", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "LANG"]
        if sys.platform == "linux":
            session = dict(os.environ, XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",
                           DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")
            options = [f"--setenv={key}={env[key]}" for key in keys]
            log = run("systemd-run", "--user", "--quiet", "--wait", "--pipe", "--collect",
                      "--unit", label, "--property=Nice=15", "--property=IOSchedulingClass=idle",
                      *options, binary, "maintain", env=session)
            scheduler = "systemd-user"
        elif sys.platform == "darwin":
            domain = f"gui/{os.getuid()}"
            plist = root / "agent.plist"
            output, errors = root / "out", root / "err"
            plist.write_bytes(plistlib.dumps(dict(Label=label, RunAtLoad=True, ProcessType="Background",
                ProgramArguments=[str(binary), "maintain"], StandardOutPath=str(output),
                StandardErrorPath=str(errors), EnvironmentVariables={k:env[k] for k in keys})))
            run("launchctl", "bootstrap", domain, plist)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    info = run("launchctl", "print", f"{domain}/{label}")
                    if "last exit code = 0" in info:
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError(f"LaunchAgent did not finish: {errors.read_text()}")
                log = output.read_text()
            finally:
                run("launchctl", "bootout", f"{domain}/{label}")
            scheduler = "launchd-gui"
        else:
            raise ValueError("expected Linux or macOS")
        try:
            report = [json.loads(line) for line in log.splitlines() if line.startswith("{")]
            if not report or (scheduler == "launchd-gui" and not any(r.get("warm") for r in report)):
                raise AssertionError("scheduler ran without exercising the fixture")
            assert (repo / "tracked").read_bytes() == (root / "linked/tracked").read_bytes()
            assert not run("git", "-C", root / "linked", "status", "--porcelain", env=env)
            args.output.write_text(json.dumps(dict(scheduler=scheduler, version=run(binary,"--version").strip(),
                reports=report, verified_clean=True), indent=2)+"\n")
        finally:
            run(binary, "clear-seeds", env=env)


if __name__ == "__main__":
    main()
