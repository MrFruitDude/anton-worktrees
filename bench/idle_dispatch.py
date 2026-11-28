"""Pair fresh Linux maintain processes on disposable registered Btrfs fixtures."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import statistics
import subprocess
import tempfile
import time


def run(*args, env):
    return subprocess.run(args, env=env, check=True, capture_output=True, text=True)


def fixture(root, baseline, count, env):
    state = root / "registered"
    env = {**env, "STRATA_HOME": str(state)}

    def init(name, *, bare=False):
        repo = root / name
        if bare:
            run("git", "init", "-q", "--bare", repo, env=env)
        else:
            run("git", "init", "-q", repo, env=env)
            (repo / "asset").write_bytes(hashlib.shake_256(b"fixture").digest(16 * 1024))
            run("git", "-C", repo, "add", "asset", env=env)
            run("git", "-C", repo, "-c", "user.name=Fixture", "-c",
                "user.email=fixture@example.invalid", "commit", "-qm", "fixture", env=env)
        run(baseline, "register", repo, env=env)
        return repo

    for index in range(count if count == 1 else count - 2):
        repo = init(f"repo-{index:02d}")
        if count > 1 and index >= count - 5:
            linked = root / f"detached-{index:02d}"
            run("git", "-C", repo, "worktree", "add", "-q", "--detach", linked, env=env)
            run("cp", "--reflink=always", repo / "asset", linked / "asset", env=env)
    if count > 1:
        init("bare", bare=True)
        replaced = init("replaced")
        replaced.rename(root / "retired")
        excluded = init("excluded")
        run(baseline, "unregister", excluded, env=env)
        run("git", "-C", excluded, "worktree", "add", "-q", "--detach", replaced, env=env)
    return state


def maintain(binary, env):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    result = run(binary, "maintain", env=env)
    wall_ms = (time.monotonic_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu_ms = 1e3 * (after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime)
    return (result.stdout, result.stderr), {"cpu_ms": cpu_ms, "wall_ms": wall_ms}


def git_calls(trace):
    commands = Counter()
    for line in trace.read_text().splitlines():
        event = json.loads(line)
        if event["event"] != "start":
            continue
        argv = event["argv"]
        for name in ("rev-parse", "worktree", "ls-files"):
            if name in argv:
                commands[name] += 1
                break
        else:
            raise RuntimeError(f"Unclassified Git command: {argv}")
    return dict(commands)


def benchmark(baseline, candidate, scratch, pairs):
    binaries = {"baseline": baseline.resolve(), "candidate": candidate.resolve()}
    scratch = scratch.resolve()
    shas = {label: hashlib.sha256(binary.read_bytes()).hexdigest()
            for label, binary in binaries.items()}
    if shas["baseline"] == shas["candidate"] or pairs < 6:
        raise ValueError("Use distinct binaries and at least six pairs.")
    filesystem = run("findmnt", "-n", "-o", "FSTYPE", "-T", scratch, env=os.environ).stdout.strip()
    if filesystem != "btrfs":
        raise ValueError(f"Scratch must use Btrfs, found {filesystem}.")

    cases = {}
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        directory = Path(temp)
        base_env = {"HOME": temp, "PATH": os.defpath, "LC_ALL": "C",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        for count in (1, 25):
            root = directory / str(count)
            root.mkdir()
            registered = fixture(root, binaries["baseline"], count, base_env)
            trials = []
            for pair in range(pairs):
                order = list(binaries) if pair % 2 == 0 else list(reversed(binaries))
                results = {}
                for label in order:
                    state = root / f"trial-{pair}-{label}"
                    shutil.copytree(registered, state)
                    env = {**base_env, "STRATA_HOME": str(state)}
                    ordinary, timing = maintain(binaries[label], env)
                    # Count actual Git process starts in a separate fresh tick, outside timing.
                    traced_state = root / f"traced-{pair}-{label}"
                    shutil.copytree(registered, traced_state)
                    trace = root / f"git-{pair}-{label}.jsonl"
                    traced, _ = maintain(binaries[label], {**env, "STRATA_HOME": str(traced_state),
                                                           "GIT_TRACE2_EVENT": str(trace)})
                    assert ordinary == traced
                    calls = git_calls(trace)
                    timing["git_processes"] = sum(calls.values())
                    timing["git_commands"] = calls
                    results[label] = ordinary
                    trials.append({"pair": pair + 1, "arm": label, **timing})
                assert results["baseline"] == results["candidate"]
                stdout, stderr = results["baseline"]
                statuses = Counter(json.loads(line)["status"] for line in stdout.splitlines())
                assert statuses == ({"idle": 1} if count == 1 else {"idle": 20, "complete": 3})
                assert stderr.count("path is not inside a Git worktree") == (count > 1)
            medians = {label: {key: statistics.median(trial[key] for trial in trials
                                                     if trial["arm"] == label)
                               for key in ("git_processes", "cpu_ms", "wall_ms")}
                       for label in binaries}
            cases[count] = {"medians": medians, "statuses": dict(statuses), "trials": trials}
            if count == 1:
                outside = root / "unregistered"
                run("git", "init", "-q", outside, env=base_env)
                checkout = root / "repo-00"
                common_key = hashlib.sha256(os.fsencode(checkout / ".git")).hexdigest()
                warm_results = []
                for label, binary in binaries.items():
                    state = root / f"warm-{label}"
                    shutil.copytree(registered, state)
                    env = {**base_env, "STRATA_HOME": str(state)}
                    overridden, _ = maintain(binary, {**env, "GIT_DIR": str(outside / ".git"),
                                                      "GIT_WORK_TREE": str(checkout)})
                    assert overridden == ("", "")
                    cache = state / "seeds" / common_key
                    cache.mkdir(mode=0o700, parents=True)
                    cache.parent.chmod(0o700)
                    request = cache / "requested.json"
                    request.write_text(json.dumps({"ref": "HEAD", "git": shutil.which("git", path=os.defpath)}))
                    try:
                        warmed, _ = maintain(binary, env)
                    finally:
                        run(binary, "clear-seeds", env=env)
                    assert not request.exists()
                    warm_results.append(warmed)
                assert warm_results[0] == warm_results[1]
                assert json.loads(warm_results[0][0].splitlines()[0]) == {"requested_warm": True}
                cases[count]["differential"] = {"pending_warm": "equal", "git_override": "equal"}
    return {"binary_sha256": shas, "filesystem": filesystem, "kernel": os.uname().release,
            "pairs_per_case": pairs, "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--pairs", type=int, default=8)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.baseline, args.candidate, args.scratch, args.pairs), indent=2))
