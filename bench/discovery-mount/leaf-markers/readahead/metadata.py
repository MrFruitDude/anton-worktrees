"""Check direct RC5 cache-hit attributes without Git status first hydrating files."""
import argparse
import json
import os
from pathlib import Path
import resource
import subprocess
import tempfile
import time

from device_io import apfs

GIT = "/opt/homebrew/bin/git"
PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def check(arm, binary, fixture, base):
    with apfs(base, owners=True) as (volume, _, _):
        repo, worktree, home, trace = (volume / k for k in ("repo", "checkout", "home", "trace"))
        home.mkdir()
        env = dict(HOME=str(home), PATH=PATH, LANG="C", GIT_CONFIG_NOSYSTEM="1",
                   STRATA_HOME=str(volume / "state"), STRATA_TRACE=str(trace))
        if arm == "advice":
            env["STRATA_EXPERIMENT_APFS_ADVICE"] = "1"

        def run(*command):
            return subprocess.check_output(command, env=env)

        run(GIT, "clone", "-q", "--no-local", fixture, repo)
        run(binary, "register", repo)
        assert any(json.loads(line).get("warm") for line in run(binary, "warm").splitlines())
        tracked = [os.fsdecode(p) for p in run(GIT, "-C", repo, "ls-files", "-z").split(b"\0") if p]
        assert len(tracked) == 6001
        start = time.perf_counter_ns()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        run(binary, "dispatch", GIT, "-C", repo, "worktree", "add", "--detach", worktree, "HEAD")
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        wall_ms = (time.perf_counter_ns() - start) / 1e6
        child_cpu_ms = 1000 * (after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime)
        assert trace.read_text().splitlines().count("seed-hit") == 1
        observed = []
        for wait in (0, 0.3):
            time.sleep(wait)
            files = [(worktree / rel).stat() for rel in tracked]
            observed.append(dict(wait_s=wait, atime_differs_from_mtime=sum(f.st_atime_ns != f.st_mtime_ns for f in files),
                                 birthtime_differs_from_mtime_at_float_precision=sum(f.st_birthtime != f.st_mtime for f in files),
                                 maximum_mtime_spread_ns=max(f.st_mtime_ns for f in files)-min(f.st_mtime_ns for f in files)))
        assert not run(GIT, "-C", worktree, "status", "--porcelain")
        run(GIT, "-C", repo, "worktree", "remove", worktree)
        assert not worktree.exists()
        run(binary, "clear-seeds")
        return dict(arm=arm, hit=True, removed=True, files=len(tracked),
                    child_cpu_ms=child_cpu_ms, wall_ms=wall_ms, observations=observed)


def main():
    parser = argparse.ArgumentParser()
    for key in ("fixture", "scratch", "anton", "candidate"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    rows = []
    for arm, binary in (("anton", args.anton), ("advice", args.candidate)):
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix="metadata-") as temp:
            rows.append(check(arm, binary, args.fixture, Path(temp)))
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
