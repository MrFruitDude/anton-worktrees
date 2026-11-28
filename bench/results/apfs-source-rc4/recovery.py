#!/usr/bin/env python3
"""Interrupt a private APFS donor mid-warm and verify the next warm."""
import argparse
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time


def wait_for_clone(process, state):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and process.poll() is None:
        located = list((state / "seeds").glob("*/rust-v1/*/.warm-building-*/apfs-donor/candidate"))
        if located:
            os.kill(process.pid, signal.SIGSTOP)
            _, status = os.waitpid(process.pid, os.WUNTRACED)
            assert os.WIFSTOPPED(status)
            if located[0].is_file():
                return located[0]
            os.kill(process.pid, signal.SIGCONT)
        time.sleep(0.001)
    raise RuntimeError("no private candidate captured while warm was active")


def trial(binary, fixture, base, scenario):
    home, repo, state = (base / name for name in ("home", "repo", "state"))
    home.mkdir()
    env = dict(HOME=str(home), STRATA_HOME=str(state), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, LANG="C", PATH="/usr/bin:/bin:/usr/sbin:/sbin")

    def git(*args):
        return subprocess.check_output(["/usr/bin/git", *args], env=env, cwd=base, timeout=30)

    def warm():
        response = subprocess.check_output([binary, "warm"], env=env, cwd=base, timeout=45)
        return [json.loads(line) for line in response.splitlines()]

    git("clone", "--quiet", "--no-local", fixture, repo)
    head = git("-C", repo, "rev-parse", "HEAD").strip().decode()
    assert subprocess.run([binary, "register", repo], env=env, cwd=base,
                          check=True, timeout=30, capture_output=True).returncode == 0
    process = subprocess.Popen([binary, "warm"], env=env, cwd=base, stdout=subprocess.PIPE)
    outsider = base / "outside"
    try:
        clone = wait_for_clone(process, state)
        if scenario == "shared_hardlink":
            os.link(clone, outsider)
        if scenario != "plain":
            os.chflags(clone, stat.UF_IMMUTABLE)
            assert clone.stat().st_flags & stat.UF_IMMUTABLE
        inode = clone.stat().st_ino
        logical = clone.stat().st_size
        process.kill()
        process.wait(timeout=10)
        assert process.returncode == -signal.SIGKILL and clone.stat().st_ino == inode
        attempt = clone.parent.parent
        assert (attempt / ".anton-warm-attempt").is_file()

        row = {"scenario": scenario, "killed_signal": signal.SIGKILL, "captured_bytes": logical,
               "captured_relative_path": str(clone.relative_to(attempt)), "head": head}
        if scenario == "shared_hardlink":
            refused = warm()
            assert not any(item.get("warm") for item in refused)
            assert clone.stat().st_ino == outsider.stat().st_ino == inode
            assert outsider.stat().st_flags & stat.UF_IMMUTABLE
            assert outsider.stat().st_nlink == 2
            row["shared_immutable_preserved"] = True
            os.chflags(outsider, 0)
            outsider.unlink()

        reports = warm()
        assert any(item.get("warm") is True for item in reports)
        assert not attempt.exists()
        assert not list((state / "seeds").glob("*/rust-v1/*/.warm-building-*"))
        published, = (state / "seeds").glob("*/rust-v1/*/*/index.sha256")
        assert (published.parent / "tree/pnpm-lock.yaml").read_bytes() == (repo / "pnpm-lock.yaml").read_bytes()
        assert not git("-C", repo, "status", "--porcelain=v1")
        row.update(reclaimed=True, published=True, warm_reports=reports)
        return row
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        if outsider.exists():
            os.chflags(outsider, 0)
        for recovered in (state / "seeds").glob("*/rust-v1/*/.warm-building-*/apfs-donor/candidate"):
            if recovered.stat().st_nlink == 1:
                os.chflags(recovered, 0)
        # Successful seeds are sealed, so clear them before cleaning the test directory.
        if state.exists():
            subprocess.run([binary, "clear-seeds"], env=env, cwd=base, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    assert args.scratch.stat().st_gid == os.getegid()
    rows = []
    for scenario in ("plain", "immutable", "shared_hardlink"):
        with tempfile.TemporaryDirectory(prefix="recovery-", dir=args.scratch) as stage:
            rows.append(trial(args.binary.resolve(), args.fixture.resolve(), Path(stage).resolve(), scenario))
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
