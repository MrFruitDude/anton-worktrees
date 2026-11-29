#!/usr/bin/env python3
"""Measure complete native Anton discovery sweeps on Linux Btrfs."""

import argparse
import hashlib
import json
import os
import platform
import resource
import shutil
import statistics
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

GIT = "/usr/bin/git"
GROUPS = 8
LEAVES_PER_GROUP = 16
REPEATS = 8
MAX_PASSES = 128
SCENARIOS = {"negative": 0, "mixed": 4, "all-positive": 16}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(args, env, cwd):
    result = subprocess.run(
        args, env=env, cwd=cwd, check=False, text=True,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
    )
    require(result.returncode == 0 and not result.stderr,
            f"{args}: exit {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def environment(home, state):
    home.mkdir(mode=0o700)
    return {
        "HOME": str(home),
        "STRATA_HOME": str(state),
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
    }


def init_repo(root, env):
    # Keep Git admin in scope without adding a scanned directory.
    repo = root / ".source"
    run([GIT, "init", "-q", "-b", "main", repo], env, root)
    run([GIT, "-C", repo, "-c", "user.name=Fixture", "-c",
         "user.email=fixture@example.invalid", "commit", "--allow-empty",
         "-qm", "discovery fixture"], env, root)
    return repo


def add_worktree(root, repo, path, env):
    run([GIT, "-C", repo, "worktree", "add", "--quiet", "--detach",
         path, "HEAD"], env, root)
    require((path / ".git").is_file(), f"missing Git pointer at {path}")


def make_fixture(root, env, positives_per_group):
    root.mkdir()
    repo = init_repo(root, env) if positives_per_group else None
    spacing = LEAVES_PER_GROUP // max(1, positives_per_group)
    for index in range(GROUPS):
        group = root / f"group-{index:02d}"
        group.mkdir()
        for leaf_index in range(LEAVES_PER_GROUP):
            leaf = group / f"leaf-{index:02d}-{leaf_index:02d}"
            if positives_per_group and leaf_index % spacing == 0:
                add_worktree(root, repo, leaf, env)
            else:
                leaf.mkdir()
    return repo


def read_status(binary, root, env, state, registered, excluded):
    status = json.loads(run([binary, "status"], env, root))
    require(status["state"] == str(state), f"{binary}: unexpected state {status}")
    expected = {
        "registered": registered,
        "excluded": excluded,
        "trusted_roots": [str(root)],
    }
    observed = {key: status[key] for key in expected}
    require(observed == expected, f"{binary}: expected {expected}, got {observed}")
    # Publish fixture-relative paths only, after checking the actual registry.
    def relative(value):
        return Path(value).relative_to(root.parent).as_posix()

    return {
        "registered": {relative(key): relative(path) for key, path in registered.items()},
        "excluded": [relative(key) for key in excluded],
        "trusted_roots": [root.name],
    }


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime, usage.ru_stime


def sweep(binary, root, env, state, *, allow_worker=False):
    cursor_path = state / "discovery.json"
    require(not cursor_path.exists(), f"cursor was already present at {cursor_path}")
    passes = []
    previous = None
    for _ in range(MAX_PASSES):
        user_before, system_before = child_cpu()
        started = time.perf_counter_ns()
        output = run([binary, "maintain"], env, root)
        elapsed = time.perf_counter_ns() - started
        user_after, system_after = child_cpu()
        require(allow_worker or not output, f"unexpected worker output: {output}")
        passes.append({
            "wall_ns": elapsed,
            "child_user_seconds": user_after - user_before,
            "child_system_seconds": system_after - system_before,
        })

        cursor = json.loads(cursor_path.read_text())
        require(cursor.get("depth") == 2, f"unexpected cursor depth: {cursor}")
        require(set(cursor["scans"]) == {str(root)}, f"unexpected scan roots: {cursor}")
        scan = cursor["scans"][str(root)]
        if scan.get("rescan_at", 0) > time.time() and "stack" not in scan:
            require(allow_worker or not (state / "seeds").exists(),
                    f"timed sweep created worker cache: {state}")
            return {
                "completed": True,
                "completion_cursor": scan,
                "passes": len(passes),
                "wall_ns": sum(entry["wall_ns"] for entry in passes),
                "child_cpu_seconds": sum(
                    entry["child_user_seconds"] + entry["child_system_seconds"]
                    for entry in passes
                ),
                "pass_timings": passes,
            }
        require(scan != previous and scan.get("stack"),
                f"cursor failed to advance: {cursor}")
        previous = scan
    raise RuntimeError(f"{binary} did not finish {root} in {MAX_PASSES} passes")


def enroll_check(binary, root, repo, private):
    private.mkdir(mode=0o700)
    state = private / "state"
    env = environment(private / "home", state)
    key = str(repo / ".git")
    run([binary, "watch", root], env, root)
    before = read_status(binary, root, env, state, {}, [])
    result = sweep(binary, root, env, state, allow_worker=True)
    enrolled = read_status(binary, root, env, state, {key: str(repo)}, [])
    run([binary, "unregister", repo], env, root)
    excluded = read_status(binary, root, env, state, {}, [key])
    run([binary, "register", repo], env, root)
    registered = read_status(binary, root, env, state, {key: str(repo)}, [])
    return {
        "before": before,
        "automatic_enrollment": enrolled,
        "explicit_unregister": excluded,
        "explicit_register": registered,
        "completion_passes": result["passes"],
    }


def measure(binary, root, repo, private):
    private.mkdir(mode=0o700)
    state = private / "state"
    env = environment(private / "home", state)
    run([binary, "watch", root], env, root)
    excluded = []
    if repo:
        run([binary, "unregister", repo], env, root)
        excluded = [str(repo / ".git")]
    read_status(binary, root, env, state, {}, excluded)
    result = sweep(binary, root, env, state)
    result["registry"] = read_status(binary, root, env, state, {}, excluded)
    return result


def summarize(pairs):
    summary = {}
    for metric in ("wall_ns", "child_cpu_seconds", "passes"):
        baseline = [pair["baseline"][metric] for pair in pairs]
        candidate = [pair["candidate"][metric] for pair in pairs]
        summary[metric] = {
            "baseline_median": statistics.median(baseline),
            "candidate_median": statistics.median(candidate),
            "paired_difference_median": statistics.median(
                b - c for b, c in zip(baseline, candidate)
            ),
        }
    return summary


def binary_identity(path):
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"sha256": digest.hexdigest()}


def benchmark(binaries, scratch):
    require(platform.system() == "Linux", "native discovery requires Linux")
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", scratch],
                                 text=True).strip()
    require(fs == "btrfs", f"expected Btrfs at {scratch}, found {fs}")
    identity = {label: binary_identity(path) for label, path in binaries.items()}
    require(identity["baseline"]["sha256"] != identity["candidate"]["sha256"],
            "baseline and candidate are byte-identical")
    result = {
        "filesystem": fs,
        "kernel": platform.release(),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "binary": identity,
        "method": {
            "pairs_per_scenario": REPEATS,
            "groups_per_root": GROUPS,
            "leaves_per_group": LEAVES_PER_GROUP,
            "timing": "Sum of maintain subprocess calls through cursor completion",
            "cache_policy": "Shared fixture per scenario, fresh state per arm; no cache flush",
            "positive_policy": "Real linked worktrees with common repository explicitly excluded",
        },
        "scenarios": {},
    }
    with tempfile.TemporaryDirectory(prefix="anton-discovery-", dir=scratch) as directory:
        work = Path(directory)
        pinned = {}
        for label, source in binaries.items():
            pinned[label] = Path(shutil.copy2(source, work / label))
            require(binary_identity(pinned[label]) == identity[label],
                    f"{label} changed while staging the executable")
        setup_env = environment(work / "fixture-home", work / "unused-state")
        control_root = work / "enrollment"
        control_root.mkdir()
        repo = init_repo(control_root, setup_env)
        group = control_root / "group"
        group.mkdir()
        add_worktree(control_root, repo, group / "linked", setup_env)
        result["enrollment_checks"] = {
            label: enroll_check(binary, control_root, repo, work / f"control-{label}")
            for label, binary in pinned.items()
        }
        for name, positives in SCENARIOS.items():
            root = work / name
            repo = make_fixture(root, setup_env, positives)
            pairs = []
            for index in range(REPEATS):
                order = ("baseline", "candidate") if index % 2 == 0 else (
                    "candidate", "baseline"
                )
                pair = {"pair": index + 1, "order": order}
                for label in order:
                    pair[label] = measure(
                        pinned[label], root, repo, work / f"{name}-{index}-{label}"
                    )
                require(pair["baseline"]["registry"] == pair["candidate"]["registry"],
                        f"different registries in {name} pair {index + 1}")
                pairs.append(pair)
            result["scenarios"][name] = {
                "positive_leaves": GROUPS * positives,
                "negative_leaves": GROUPS * (LEAVES_PER_GROUP - positives),
                "summary": summarize(pairs),
                "pairs": pairs,
            }
        for label, path in pinned.items():
            require(binary_identity(path) == identity[label],
                    f"staged {label} changed during measurement")
    require(
        {label: binary_identity(path) for label, path in binaries.items()} == identity,
        "binary changed during measurement",
    )
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True,
                        help="Existing Btrfs directory that permits executable files")
    parser.add_argument("--output", type=Path, help="Write JSON here instead of stdout")
    args = parser.parse_args()
    try:
        binaries = {
            label: getattr(args, label).resolve(strict=True)
            for label in ("baseline", "candidate")
        }
        for path in binaries.values():
            require(path.is_file() and os.access(path, os.X_OK), f"not executable: {path}")
        result = benchmark(binaries, args.scratch.resolve(strict=True))
        payload = json.dumps(result, indent=2) + "\n"
        if args.output:
            args.output.write_text(payload)
        else:
            print(payload, end="")
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
