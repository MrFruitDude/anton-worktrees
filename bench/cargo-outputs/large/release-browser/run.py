"""Compare stock Git navigation with released alpha.5 Cargo maintenance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "browser"))
import run as prior
import thread_open
import thread_open_holdout as holdout

T3_VERSION = "0.1.14-nightly.20261127.5345"
CLICKS = 12
MIB = 1 << 20


def maintain(args, root, env):
    attempts = []
    for step in range(4):
        trace = root / f"cargo-{step}.tsv"
        command = ["/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "2", "-n", "7",
                   args.trace, trace, args.candidate, "maintain"]
        start = time.monotonic_ns()
        report = json.loads(subprocess.check_output(command, env=env, text=True, timeout=85))
        end = time.monotonic_ns()
        cargo = report["cargo_outputs"]["debug"]
        calls = []
        for line in trace.read_text().splitlines():
            begin, finish, status, dest_status, accepted, offset, length, source, dest = line.split("\t")
            if "/target/debug/deps/" not in source:
                continue
            assert "/target/debug/deps/" in dest and source.endswith(".rlib") and dest.endswith(".rlib")
            calls.append({"start_ns": int(begin), "end_ns": int(finish), "return": int(status),
                          "status": int(dest_status), "accepted": int(accepted), "offset": int(offset),
                          "length": int(length), "source": source.replace(str(root), "<trial>"),
                          "destination": dest.replace(str(root), "<trial>")})
        accepted = sum(row["accepted"] for row in calls if row["return"] == row["status"] == 0)
        assert accepted == cargo["bytes_accepted"], (accepted, cargo)
        attempts.append({"start_ns": start, "end_ns": end, "cargo": cargo, "calls": calls})
        if not accepted and not cargo["limited"]:
            break
    return attempts


def inside(outer, inner):
    return outer[0] < inner[0] <= inner[1] < outer[1]


def measure(args, root, env, url, token, rounds):
    env = {**env, "TMPDIR": args.temporary}
    prior.CLICKS = 2
    worker_env, checks, before_checks, extents, pre_extents, edits = prior.setup_backlog(
        args, root, env, "candidate"
    )
    order = args.order
    original = thread_open.http
    measured = []
    count = -4
    worker = None
    attempts = []

    def observe(endpoint, data=None, method=None):
        nonlocal count, worker, attempts
        if not endpoint.endswith("/execute/async"):
            return original(endpoint, data, method)
        step = count
        count += 1
        if step < 0:
            return original(endpoint, data, method)
        arm = order[step // CLICKS]
        if step % CLICKS == 0:
            if arm == "candidate":
                worker = pool.submit(maintain, args, root, worker_env)
            elif worker is not None:
                attempts = worker.result()
        started = time.monotonic_ns()
        result = original(endpoint, data, method)
        ended = time.monotonic_ns()
        ms = result["value"]["ms"]
        duration = int(ms * 1e6)
        measured.append({"arm": arm, "ms": ms,
                         "inner_click_window": [ended - duration + 1_000_000, started + duration - 1_000_000]})
        return result

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open, "http", observe):
        cold, warm = thread_open.browser(args, root, env, url, token, rounds)
        attempts = worker.result()
    post = checks()
    assert before_checks == post
    after_extents = extents()
    assert "shared" in after_extents and "encoded" not in after_extents
    accepted = [call for attempt in attempts for call in attempt["calls"]
                if call["return"] == call["status"] == 0 and call["accepted"]]
    assert accepted
    for row in measured:
        lower, upper = row["inner_click_window"]
        assert row["arm"] != "stock" or all(
            attempt["end_ns"] <= lower or upper <= attempt["start_ns"] for attempt in attempts
        )
        row["maintenance_overlap"] = any(max(lower, part["start_ns"]) < min(upper, part["end_ns"])
                                         for part in attempts)
        row["kernel_calls_wholly_inside"] = sum(inside((lower, upper), (call["start_ns"], call["end_ns"]))
                                               for call in accepted)
    payload = sum(row["size"] for row in post["files"])
    assert sum(call["accepted"] for call in accepted) == payload
    writes = edits()
    assert writes["started_shared"]
    arms = {}
    for arm in order:
        clicks = [row for row in measured if row["arm"] == arm]
        values = sorted(row["ms"] for row in clicks)
        arms[arm] = {"median_ms": statistics.median(values),
                     "p95_ms": values[math.ceil(.95 * len(values)) - 1],
                     "process_overlap_clicks": sum(row["maintenance_overlap"] for row in clicks),
                     "kernel_overlap_clicks": sum(bool(row["kernel_calls_wholly_inside"]) for row in clicks)}
    args.measurement = {"order": order, "arms": arms, "clicks": measured, "attempts": attempts,
                        "bytes": payload, "checksums": post, "before_fiemap": pre_extents,
                        "after_fiemap": after_extents, "writes": writes}
    return cold, warm


def wait_for_t3(url, process):
    deadline = time.monotonic() + 75
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"T3 exited with status {process.returncode}")
        try:
            return thread_open.http(url)
        except OSError:
            time.sleep(.2)
    raise RuntimeError("T3 startup exceeded 75 seconds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "candidate", "archive", "trace", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--artifacts", nargs="+", type=Path, required=True)
    args = parser.parse_args()
    for name in ("t3", "candidate", "archive", "trace"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    args.artifacts = [p.resolve(strict=True) for p in args.artifacts]
    assert holdout.output("ip", "-br", "link").split()[0] == "lo"
    assert len(holdout.output("ip", "-br", "link").splitlines()) == 1
    assert holdout.output("findmnt", "-n", "-o", "FSTYPE", "-T", HERE) == "btrfs"
    digest, name = args.archive.with_suffix(".gz.sha256").read_text().split()
    assert name == args.archive.name and digest == holdout.sha(args.archive)
    assert holdout.output(args.candidate, "--version") == "strata-worktrees 0.3.0-alpha.5"
    assert holdout.output(args.t3, "--version", timeout=60) == f"t3 v{T3_VERSION}"
    args.chromium = "/usr/bin/chromium"
    args.chromedriver = "/usr/bin/chromedriver"
    args.node = "/usr/bin/node"
    args.path = "/usr/bin:/bin"
    args.messages = 80
    args.rounds = CLICKS * 2
    orders = [("stock", "candidate"), ("candidate", "stock")] * 2
    seed = 431569
    random.Random(seed).shuffle(orders)
    result = {
        "state": "running", "blocks": [], "orders": orders, "order_seed": seed,
        "t3_sha256": holdout.sha(args.t3), "worker_sha256": holdout.sha(args.candidate),
        "archive_sha256": digest, "runner_sha256": holdout.sha(__file__),
        "trace_sha256": holdout.sha(args.trace), "kernel": platform.release(),
        "chromium": holdout.output(args.chromium, "--version"),
        "chromedriver": holdout.output(args.chromedriver, "--version"),
        "clicks_per_arm": CLICKS, "network": "private namespace with loopback only",
    }

    def save():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(result, indent=2) + "\n")
        temp.replace(args.output)

    def with_bash(command, log, cwd, env):
        return thread_open.service(command, log, cwd, {**env, "SHELL": "/bin/bash", "TMPDIR": args.temporary})

    save()
    try:
        for index, args.order in enumerate(orders, 1):
            with (tempfile.TemporaryDirectory(prefix="b-", dir=HERE) as scratch,
                  tempfile.TemporaryDirectory(prefix="t3a-", dir="/tmp") as args.temporary):
                load_before = os.getloadavg()
                with (patch.object(holdout, "browser", measure),
                      patch.object(holdout, "wait", wait_for_t3),
                      patch.object(holdout, "service", with_bash)):
                    row = holdout.trial(args, Path(scratch), "stock")
                assert row["version"] == T3_VERSION
                for click in row["cold"] + row["warm"]:
                    click["href"] = f"/fixture-{click['thread']}"
                scratch_bytes = sum(int(line.split()[0]) for line in
                                    holdout.output("du", "-sb", scratch, args.temporary).splitlines())
                assert scratch_bytes < 500 * MIB
                row.update(args.measurement, block=index, apparent_scratch_bytes=scratch_bytes,
                           load_before=load_before, load_after=os.getloadavg())
                result["blocks"].append(row)
                save()
                print(f"pair {index}: {row['arms']}", flush=True)
        result["state"] = "complete"
    except BaseException as exc:
        result["state"] = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        result["error_type"] = type(exc).__name__
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
