#!/usr/bin/env python3
"""Measure sealed package browser clicks with observed Btrfs large-Bun ioctls."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BENCH))
import thread_open
import thread_open_holdout as holdout
from thread_open_overlap import clock_offset, seconds_ns

MIB = 1 << 20
PAYLOAD = 120 * MIB
WINDOW = 4 * MIB
CLICKS = 8
ORDERS = (("stock", "active"), ("active", "stock"))
T3_SHA = "d71f30db86ab301b7e0c59ab5aa9c8467806b21108ca613f438167c4b091850c"
WORKER_SHA = "5a53127c7019104bfce3cce7e717b14314466c9eaf126942d99c6bc2aa2230b2"
EXPECTED_VERSION = "0.1.14-nightly.20261128.5413"


def setup_backlog(args, root, env):
    out = holdout.output
    folder = root / "background"
    folder.mkdir()
    out("btrfs", "property", "set", folder, "compression", "none", env=env)
    source, destination = (folder / name for name in ("main", "linked"))
    out("git", "init", "--quiet", "--initial-branch=main", source, env=env)

    def git(repo, *argv):
        return out("git", "-C", repo, "-c", "user.name=Fixture",
                   "-c", "user.email=bench@example.invalid", *argv, env=env)

    (source / ".gitignore").write_text("node_modules/\n")
    (source / "tracked.txt").write_text("public synthetic backlog\n")
    git(source, "add", ".")
    git(source, "commit", "--quiet", "-m", "Backlog fixture")
    git(source, "worktree", "add", "--quiet", "--detach", destination)
    parts = "node_modules/.bun/fixture@1.0.0/node_modules/fixture/payload"
    left, right = source / parts, destination / parts
    for file in (left, right):
        file.parent.mkdir(parents=True)
    rng = random.Random(5413)
    content = hashlib.sha256()
    with left.open("wb") as a, right.open("wb") as b:
        for _ in range(PAYLOAD // WINDOW):
            data = rng.randbytes(WINDOW)
            a.write(data)
            b.write(data)
            content.update(data)
        a.flush()
        b.flush()
        os.fsync(a.fileno())
        os.fsync(b.fileno())
    assert left.stat().st_ino != right.stat().st_ino
    def evidence():
        return {
            "payloads": [holdout.sha(path) for path in (left, right)],
            "tracked": [holdout.manifest(repo) for repo in (source, destination)],
            "status": [git(repo, "status", "--porcelain", "--untracked-files=all")
                       for repo in (source, destination)],
            "distinct_inodes": left.stat().st_ino != right.stat().st_ino,
        }
    pre = evidence()
    assert pre["payloads"] == [content.hexdigest()] * 2
    assert pre["status"] == ["", ""] and len(set(pre["tracked"])) == 1
    extents = out("filefrag", "-v", left, right, env=env)
    assert "shared" not in extents and "encoded" not in extents
    worker_env = {**env, "STRATA_HOME": str(folder / "state"), "STRATA_BUN_OUTPUTS": "1"}
    out(args.rust, "register", source, env=worker_env)
    return worker_env, evidence, pre, left, right


def maintain(args, root, env, step):
    time.sleep(args.launch_delay)
    trace = root / f"worker-{step}.log"
    offset_start = clock_offset()
    stdout = subprocess.check_output(
        [args.strace, "--seccomp-bpf", "-f", "--always-show-pid", "-yy",
         "--absolute-timestamps=unix,ns", "--syscall-times=ns",
         "-e", "trace=execve,ioctl,setpriority,ioprio_set", "-o", trace,
         "/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "3", args.rust, "maintain"],
        env=env, text=True, timeout=30,
    )
    offset_end = clock_offset()
    offset_lo, offset_hi = min(offset_start[0], offset_end[0]), max(offset_start[1], offset_end[1])
    assert offset_hi - offset_lo < 500_000, "clock conversion unstable"
    offset = (offset_lo + offset_hi) // 2
    error = offset_hi - offset_lo + 1_000_000
    data = [json.loads(line) for line in stdout.splitlines()]
    assert len(data) == 1 and "bun_outputs" in data[0]
    report = data[0]
    ranges = []
    lines = trace.read_text().splitlines()
    assert any("setpriority(PRIO_PROCESS, 0, 15) = 0" in line for line in lines)
    assert any("ioprio_set(" in line and "IOPRIO_CLASS_IDLE" in line and " = 0 " in line for line in lines)
    for line in lines:
        if "FIDEDUPERANGE" not in line or "status=0" not in line or ") = 0 " not in line:
            continue
        n = int(re.search(r"bytes_deduped=(\d+)", line)[1])
        if n == WINDOW and "/node_modules/.bun/" in line:
            start = seconds_ns(line.split()[1]) + offset
            elapsed = seconds_ns(re.search(r"<([0-9.]+)>$", line)[1])
            ranges.append({"start_ns": start, "end_ns": start + elapsed, "accepted_bytes": n})
    trace.unlink()
    bun = report["bun_outputs"]
    assert sum(r["accepted_bytes"] for r in ranges) == bun["bytes_accepted"]
    assert bun["bytes_submitted"] <= 16 * MIB
    assert bun.get("large_max_window_bytes", 0) <= WINDOW
    return {"uncertainty_ns": error, "calls": ranges, "bun": bun}


def measure_browser(args, root, env, url, token, rounds):
    worker_env, checks, pre, left, right = setup_backlog(args, root, env)
    order = ORDERS[args.block]
    original = thread_open.http
    timings, workers = [], []
    count = -4

    def observe(endpoint, data=None, method=None):
        nonlocal count
        if not endpoint.endswith("/execute/async"):
            return original(endpoint, data, method)
        step = count
        count += 1
        if step < 0:
            return original(endpoint, data, method)
        arm = order[step // CLICKS]
        worker = pool.submit(maintain, args, root, worker_env, step) if arm == "active" else None
        before = time.monotonic_ns()
        response = original(endpoint, data, method)
        after = time.monotonic_ns()
        ms = response["value"]["ms"]
        duration = int(ms * 1e6)
        # The actual browser timer is nested in the HTTP request. This inner
        # interval must lie inside the click even without a browser clock map.
        lower, upper = after - duration + 1_000_000, before + duration - 1_000_000
        row = {"arm": arm, "ms": ms, "click_window_ns": [lower, upper], "fully_inside_calls": 0}
        if worker is not None:
            outcome = worker.result()
            workers.append(outcome)
            error = outcome["uncertainty_ns"]
            row["fully_inside_calls"] = sum(
                lower < call["start_ns"] - error
                and call["end_ns"] + error < upper
                for call in outcome["calls"]
            )
            row["possibly_intersecting_calls"] = sum(
                max(lower, call["start_ns"] - error) < min(upper, call["end_ns"] + error)
                for call in outcome["calls"]
            )
        timings.append(row)
        return response

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open, "http", observe):
        cold, warm = thread_open.browser(args, root, env, url, token, rounds)
    assert len(timings) == rounds and len(workers) == CLICKS
    post = checks()
    assert pre == post
    extent_view = holdout.output("filefrag", "-v", left, right, env=env)
    assert "shared" in extent_view and "encoded" not in extent_view
    assert sum(row["bun"]["bytes_accepted"] for row in workers) == PAYLOAD
    args.measurement = {
        "clicks": timings, "workers": workers, "content_checks": post,
        "initially_unshared_finally_shared": True,
        "qualified_clicks": sum(row["fully_inside_calls"] > 0 for row in timings),
        "whole_inside_4mib_calls": sum(row["fully_inside_calls"] for row in timings),
    }
    return cold, warm


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("t3", "rust", "strace", "scratch", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--launch-delay", type=float, default=.015)
    parser.add_argument("--strict-binary", action="store_true", help="Require the original worker digest")
    a = parser.parse_args()
    for key in ("t3", "rust", "strace", "scratch"):
        setattr(a, key, getattr(a, key).resolve(strict=True))
    assert holdout.output("findmnt", "-n", "-o", "FSTYPE", "-T", a.scratch) == "btrfs"
    assert holdout.sha(a.t3) == T3_SHA
    worker_sha = holdout.sha(a.rust)
    if a.strict_binary and worker_sha != WORKER_SHA:
        parser.error("worker binary differs from the original benchmark build")
    assert holdout.output(a.t3, "--version") == f"t3 v{EXPECTED_VERSION}"
    a.chromium = "/usr/bin/chromium"
    a.chromedriver = Path("/usr/bin/chromedriver")
    a.node = Path("/usr/bin/node")
    a.path = "/usr/bin:/bin"
    a.messages = 80
    a.rounds = CLICKS * 2
    result = {
        "state": "running", "filesystem": "btrfs", "kernel": platform.release(),
        "t3_version": EXPECTED_VERSION, "t3_sha256": T3_SHA, "worker_sha256": worker_sha,
        "requested_worker_source": "43c076f8bf18",
        "chromium": holdout.output(a.chromium, "--version"),
        "chromedriver": holdout.output(a.chromedriver, "--version").split(" (", 1)[0],
        "orders": ORDERS, "launch_delay_seconds": a.launch_delay, "blocks": [],
    }

    def save():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)

    save()
    stock_service = holdout.service

    def with_bash(command, log, cwd, env):
        return stock_service(command, log, cwd, {**env, "SHELL": "/bin/bash"})

    try:
        for block in range(len(ORDERS)):
            a.block = block
            with tempfile.TemporaryDirectory(prefix="browser-pair-", dir=a.scratch) as scratch:
                load_before = os.getloadavg()
                with patch.object(holdout, "browser", measure_browser), patch.object(holdout, "service", with_bash):
                    row = holdout.trial(a, Path(scratch), "stock")
                assert row["version"] == EXPECTED_VERSION
                for click in row["cold"] + row["warm"]:
                    click["href"] = "/fixture-" + str(click["thread"])
                row.update(a.measurement, block=block + 1, order=ORDERS[block],
                           load_before=load_before, load_after=os.getloadavg())
                result["blocks"].append(row)
                save()
                print(f"pair {block + 1}: {row['qualified_clicks']} observed click overlaps", flush=True)
        result["state"] = "complete" if all(row["qualified_clicks"] for row in result["blocks"]) else "no-overlap"
    except Exception as exc:
        result["state"] = "failed"
        result["error_type"] = type(exc).__name__
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
