"""Compare fresh checkout times with publishing an aged checkout by rename."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time


def trial(root):
    env = dict(PATH=os.defpath, HOME=str(root), TMPDIR=str(root), LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)

    def cmd(*args):
        result = subprocess.run(args, env=env, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout.strip()

    def git(tree, *args):
        return cmd("git", "-C", tree, *args)

    def commit(repo, revision):
        (repo / "main.c").write_text(f'#include <stdio.h>\nint main(void) {{ puts("{revision}"); }}\n')
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", revision)
        return git(repo, "rev-parse", "HEAD")

    def next_second(after):
        # Native timestamps for every file, with the three events unambiguously ordered.
        boundary = after // 10**9 + 1
        time.sleep(max(0, boundary + 0.02 - time.time()))

    repo, slot, aged, fresh = [root / name for name in ("repo", "prepared", "aged", "fresh")]
    cmd("git", "init", "-q", repo)
    (repo / "Makefile").write_text("$(APP): main.c\n\t$(CC) $< -o $@\n")
    old = commit(repo, "A")
    requested = commit(repo, "B")
    git(repo, "worktree", "add", "-q", "--detach", slot, requested)
    slot_time = (slot / "main.c").stat().st_mtime_ns
    git(repo, "checkout", "-q", "--detach", old)
    next_second(slot_time)
    outputs = {arm: root / (arm + "-app") for arm in ("fresh", "aged")}
    for output in outputs.values():
        cmd("make", "-s", "-C", repo, "APP=" + str(output))
        assert cmd(output) == "A"
    output_times = {arm: path.stat().st_mtime_ns for arm, path in outputs.items()}
    next_second(max(output_times.values()))
    git(repo, "worktree", "add", "-q", "--detach", fresh, requested)
    git(repo, "worktree", "move", slot, aged)
    rows = {}
    for arm, tree in (("fresh", fresh), ("aged", aged)):
        assert git(tree, "rev-parse", "HEAD") == requested and not git(tree, "status", "--porcelain")
        assert (tree / "main.c").read_bytes() == (fresh / "main.c").read_bytes()
        cmd("make", "-s", "-C", tree, "APP=" + str(outputs[arm]))
        rows[arm] = dict(source_mtime_ns=(tree / "main.c").stat().st_mtime_ns,
                         old_build_mtime_ns=output_times[arm], executable_output=cmd(outputs[arm]))
    assert rows["fresh"]["executable_output"] == "B" and rows["aged"]["executable_output"] == "A"
    assert rows["aged"]["source_mtime_ns"] == slot_time
    os.utime(aged / "main.c")
    cmd("make", "-s", "-C", aged, "APP=" + str(outputs["aged"]))
    assert cmd(outputs["aged"]) == "B" and not git(aged, "status", "--porcelain")
    return dict(platform=platform.system(), git=cmd("git", "--version"),
                make=cmd("make", "--version").splitlines()[0], expected_output="B", arms=rows,
                after_refreshing_aged_source_mtime="B")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve()) as folder:
        print(json.dumps(trial(Path(folder)), indent=2))
