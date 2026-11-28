"""Compare Strata and duperemove on disposable stock Git worktrees on Btrfs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from t3_rpc import ROOT, fixture

sys.path.insert(0, str(ROOT))
from linux_bench import unique_extent_bytes
from linux_worker import scan


FILES = 128
FILE_BYTES = 128 * 1024
WORKTREES = 10
BUDGET = dict(max_indexes=2, max_files=2048, max_bytes=128 << 20)
EXPECTED_BEFORE = FILES * FILE_BYTES * (WORKTREES + 1)
EXPECTED_AFTER = FILES * FILE_BYTES


def git(repo, *args, env):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, *args], env=env,
    )


def tracked_files(tree, env):
    return [tree / os.fsdecode(name) for name in git(tree, "ls-files", "-z", env=env).split(b"\0")
            if name and not (tree / os.fsdecode(name)).is_symlink()]


def file_signature(path):
    info = path.stat()
    return info.st_ino, info.st_mode, info.st_mtime_ns, hashlib.sha256(path.read_bytes()).digest()


def elapsed(call):
    started = time.perf_counter()
    value = call()
    return value, round(time.perf_counter() - started, 6)


def strata_trial(repo, state, env):
    def cold():
        for index in range(64):
            details = scan(repo, state_dir=state, **BUDGET)
            if details["worktrees"] != WORKTREES + 1:
                raise RuntimeError("Strata did not find all of the fixture worktrees")
            if details["status"] == "complete":
                return index + 1
            if details["status"] != "limited":
                raise RuntimeError("Strata failed to finish deduplication")
        raise RuntimeError("Strata exceeded the fixture's slice limit")

    with patch.dict(os.environ, env, clear=True):
        slices, cold_wall = elapsed(cold)
        idle_times = []
        for _ in range(3):
            details, wall = elapsed(lambda: scan(repo, state_dir=state, **BUDGET))
            if (details["status"] != "idle" or details["files_checked"] or details["bytes_submitted"]
                    or details["reindexed_worktrees"]):
                raise RuntimeError("Strata reread worktree data on an idle pass")
            idle_times.append(wall)
    return dict(cold_seconds=cold_wall, cold_slices=slices, idle_seconds=idle_times,
                idle_reread_bytes=0, idle_reread_evidence="No tracked files checked or kernel bytes submitted")


def duperemove_trial(binary, measured, state, env):
    input_paths = b"".join(os.fsencode(path) + b"\n" for path in measured)

    def invoke(quiet):
        options = ["-q"] if quiet else []
        result = subprocess.run(
            [binary, *options, "-d", f"--hashfile={state}", "-"], input=input_paths,
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if result.returncode:
            raise RuntimeError(f"duperemove exited with status {result.returncode}")
        return result.stdout

    _, cold_wall = elapsed(lambda: invoke(quiet=True))
    idle_times = [elapsed(lambda: invoke(quiet=True))[1] for _ in range(3)]
    # The progress UI sleeps while observing the scan, so audit separately.
    audit = invoke(quiet=False)
    counts = re.findall(rb"Bytes scanned: (\d+)/(\d+)", audit)
    if not counts or any(scanned != b"0" or total != b"0" for scanned, total in counts):
        raise RuntimeError("duperemove did not report zero scanned idle bytes")
    return dict(cold_seconds=cold_wall, idle_seconds=idle_times,
                idle_reread_bytes=0, idle_reread_evidence="Untimed verbose pass reported zero bytes scanned")


def trial(base, tool, binary):
    repo = base / "repo"
    native_path = "/usr/bin:/bin"
    env = dict(PATH=native_path, LANG="C", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=str(base / "xdg"))
    fixture(repo, FILES, FILE_BYTES, native_path)
    trees = [repo]
    for index in range(WORKTREES):
        destination = base / f"worktree-{index:02}"
        git(repo, "worktree", "add", "--quiet", "--detach", destination, "HEAD", env=env)
        trees.append(destination)
    measured = [path for tree in trees for path in tracked_files(tree, env)]
    if len(measured) != FILES * len(trees):
        raise RuntimeError("fixture contains an unexpected number of tracked regular files")
    before = unique_extent_bytes(measured)
    if before != EXPECTED_BEFORE:
        raise RuntimeError("fixture did not start with independent physical extents")
    identities = [file_signature(path) for path in measured]
    expected_hashes = [signature[-1] for signature in identities[:FILES]]
    if any(identities[index][-1] != expected_hashes[index % FILES] for index in range(len(measured))):
        raise RuntimeError("fixture checkouts differ")
    if tool == "strata":
        result = strata_trial(repo, base / "worker-state", env)
    else:
        result = duperemove_trial(binary, measured, base / "duperemove.sqlite3", env)
    after = unique_extent_bytes(measured)
    if after != EXPECTED_AFTER:
        raise RuntimeError(f"{tool} left unexpected physical allocation: {after} bytes")
    if identities != [file_signature(path) for path in measured]:
        raise RuntimeError("deduplication changed tracked bytes, inodes, modes, or mtimes")
    if any(git(tree, "status", "--porcelain=v1", env=env) for tree in trees):
        raise RuntimeError("a deduplicated worktree is no longer clean")
    return dict(tool=tool, unique_physical_bytes_before=before, unique_physical_bytes_after=after,
                contents_and_status_verified=True, **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duperemove", type=Path, required=True)
    parser.add_argument("--package-sha256", help="checksum verified when obtaining the comparison binary")
    parser.add_argument("--parent", type=Path, default=Path.cwd(), help="existing Btrfs directory for temporary fixtures")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or subprocess.check_output(["stat", "-f", "-c", "%T", args.parent]).strip() != b"btrfs":
        parser.error("requires Btrfs on Linux")
    binary = args.duperemove.resolve(strict=True)
    rounds = []
    for number, order in enumerate((("strata", "duperemove"), ("duperemove", "strata"), ("strata", "duperemove")), 1):
        runs = []
        for tool in order:
            print(f"Pair {number}: {tool}", file=sys.stderr, flush=True)
            with tempfile.TemporaryDirectory(dir=args.parent, prefix="strata-dedup-comparison-") as directory:
                runs.append(trial(Path(directory).resolve(), tool, binary))
        rounds.append(runs)
    medians = {}
    for tool in ("strata", "duperemove"):
        runs = [run for pair in rounds for run in pair if run["tool"] == tool]
        medians[tool] = dict(cold_seconds=statistics.median(run["cold_seconds"] for run in runs),
                             idle_seconds=statistics.median(wall for run in runs for wall in run["idle_seconds"]))
    report = dict(
        platform=platform.system(), kernel=platform.release(), filesystem="btrfs",
        git_version=subprocess.check_output(["/usr/bin/git", "--version"], text=True).strip(),
        duperemove_version=subprocess.check_output([binary, "--version"], text=True).strip(),
        duperemove_binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        duperemove_package_sha256=args.package_sha256,
        worker_sha256=hashlib.sha256((ROOT / "linux_worker.py").read_bytes()).hexdigest(),
        fixture=dict(files_per_tree=FILES, bytes_per_file=FILE_BYTES, linked_worktrees=WORKTREES),
        protocol=dict(
            allocation="FIEMAP union of uncompressed data extents for tracked regular files only. Git objects, metadata and state databases excluded.",
            timing="Three alternating fresh pairs, with stock Git checkouts and prewarmed filesystem cache. Strata drains its bounded queue. Duperemove uses defaults with -q -d --hashfile and tracked files on stdin. Three unchanged timed runs reuse each arm's state.",
            idle="The tools' work counters report zero idle payload rereads. Duperemove counters come from a separate untimed verbose repeat.",
        ),
        worker_budget=BUDGET, rounds=rounds, medians=medians,
    )
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
