"""Full-source native first status on fresh worktrees, with demand-driven parallel reads."""

import importlib.util
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REFERENCE = (HERE / "snapshots.py" if HERE == Path("/bench") else
             HERE.parents[1] / "aligned-git-pack/fs-compression/snapshots/run.py")
spec = importlib.util.spec_from_file_location("snapshots", REFERENCE)
snapshots = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snapshots)

SHA = "7f049ffd96d279f90ccb750d467e9d66d20f167b67bc6661befbf148a371af07"
ORDERS = (("stock", "rc7", "parallel"), ("parallel", "rc7", "stock"))


def cpu_ns():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return round((usage.ru_utime + usage.ru_stime) * 1e9) + time.process_time_ns()


def trial(arm, pair):
    output, git = snapshots.output, snapshots.git
    creations, statuses = [], []

    def checkout(command, env):
        if "worktree" not in command or "add" not in command:
            return output(command, env)
        start = cpu_ns()
        result = output(command, env)
        creations.append(cpu_ns() - start)
        return result

    def status(repo, env, *args, **kwargs):
        if args != ("status", "--porcelain=v1") or len(statuses) == snapshots.LINKED:
            return git(repo, env, *args, **kwargs)
        assert repo.name == f"worktree-{len(statuses):02d}" and not kwargs
        cpu, start = cpu_ns(), time.monotonic_ns()
        if arm in ("parallel", "advice"):
            args = [snapshots.WRITER, repo] + (["--advice"] if arm == "advice" else [])
            cmd = subprocess.run(args, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
            label, files, size = cmd.stderr.split()
            assert label == b"prefetch"
            key = "advised_bytes" if arm == "advice" else "prefetch_bytes"
            detail = {"prefetch_opened": int(files), key: int(size)}
            data = cmd.stdout
        else:
            detail = {}
            data = git(repo, env, *args)
        statuses.append(dict(cpu_ns=cpu_ns()-cpu, wall_ns=time.monotonic_ns()-start, **detail))
        return data

    with (patch.object(snapshots, "RC6_SHA", SHA), patch.object(snapshots, "output", checkout),
          patch.object(snapshots, "git", status)):
        row = snapshots.trial(arm, pair)
    assert len(statuses) == len(creations) == snapshots.LINKED
    row["first_status"] = statuses
    row["create_cpu_ns"] = creations
    return row


def verify(rows):
    for row in rows:
        assert row["linked_worktrees"] == 12 and row["verified_paths"] == 6001
        assert row["original_pack"] == row["final_packs"] and row["cross_worktree_link_and_rename"]
        assert len(row["first_status"]) == len(row["create_cpu_ns"]) == 12
        assert [s["seed_hits"] for s in row["checkouts"]] == (
            [0] * 12 if row["arm"] == "stock" else list(range(1, 13)))
        if row["arm"] in ("parallel", "advice"):
            key = "advised_bytes" if row["arm"] == "advice" else "prefetch_bytes"
            assert all(0 < s[key] <= 114354961 and 0 < s["prefetch_opened"] <= 6001
                       for s in row["first_status"])


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        with patch.object(snapshots, "__file__", __file__):
            snapshots.guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        values = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split() if "=" in item)
        print(json.dumps(trial(values["strata_arm"], int(values["strata_pair"]))))
    else:
        orders = ORDERS
        if "--compare-advice" in sys.argv:
            sys.argv.remove("--compare-advice")
            orders = (("parallel", "advice"), ("advice", "parallel"))
        snapshots.host(guest_driver=Path(__file__), release_sha=SHA, default_orders=orders,
                       method=__doc__, release_name="rc7", check_runs=verify)
