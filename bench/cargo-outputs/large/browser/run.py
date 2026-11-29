#!/usr/bin/env python3
"""Measure sealed package browser clicks with observed Btrfs large Cargo artifact ioctls."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from threading import Timer
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(BENCH))
import thread_open
import thread_open_holdout as holdout

MIB = 1 << 20
WINDOW = 4 * MIB
CLICKS = 4
ORDERS = (("control", "candidate"), ("candidate", "control"))
EXPECTED_VERSION = "0.1.14-nightly.20261127.5345"


def setup_backlog(args, root, env, arm):
    out = holdout.output
    folder = root / arm
    folder.mkdir()
    out("btrfs", "property", "set", folder, "compression", "none", env=env)
    source, destination = (folder / name for name in ("main", "linked"))
    out("git", "init", "--quiet", "--initial-branch=main", source, env=env)

    def git(repo, *argv):
        return out("git", "-C", repo, "-c", "user.name=Fixture",
                   "-c", "user.email=bench@example.invalid", *argv, env=env)

    (source / ".gitignore").write_text("target/\n")
    (source / "tracked.txt").write_text("public synthetic backlog\n")
    git(source, "add", ".")
    git(source, "commit", "--quiet", "-m", "Backlog fixture")
    git(source, "worktree", "add", "--quiet", "--detach", destination)
    for repo in (source, destination):
        (repo / "target/debug/deps").mkdir(parents=True)
    pairs = []
    for index in range(CLICKS):
        artifact = args.artifacts[index % len(args.artifacts)]
        rel = f"target/debug/deps/libzerocopy-{index:016x}.rlib"
        paths = [repo / rel for repo in (source, destination)]
        for path in paths:
            out("cp", "--reflink=never", "--sparse=never", artifact, path, env=env)
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
        pairs.append((paths, holdout.sha(artifact)))

    def evidence():
        rows = []
        for paths, digest in pairs:
            payloads = [holdout.sha(path) for path in paths]
            assert payloads == [digest] * 2
            assert paths[0].stat().st_ino != paths[1].stat().st_ino
            rows.append({"path": str(paths[0].relative_to(source)), "sha256": digest,
                         "size": paths[0].stat().st_size, "inodes": [p.stat().st_ino for p in paths]})
        tracked = [holdout.manifest(repo) for repo in (source, destination)]
        status = [git(repo, "status", "--porcelain", "--untracked-files=all") for repo in (source, destination)]
        assert status == ["", ""] and len(set(tracked)) == 1
        return {"files": rows, "tracked": tracked, "status": status}

    def extents():
        return out("filefrag", "-v", *(path for paths, _ in pairs for path in paths),
                   env=env).replace(str(root), "<trial>")

    def edit_checks():
        eligible = [(paths, digest) for paths, digest in pairs
                    if "shared" in out("filefrag", "-v", *paths, env=env)]
        paths, digest = (eligible or pairs)[0]
        for edited, peer in (paths, paths[::-1]):
            with edited.open("r+b") as file:
                file.seek(MIB)
                before = file.read(4096)
                file.seek(MIB)
                file.write(bytes(value ^ 255 for value in before))
                file.flush()
                os.fsync(file.fileno())
                assert holdout.sha(edited) != digest
                assert holdout.sha(peer) == digest
                file.seek(MIB)
                file.write(before)
                file.flush()
                os.fsync(file.fileno())
                assert holdout.sha(edited) == digest
        return {"path": str(paths[0].relative_to(source)),
                "started_shared": bool(eligible), "both_write_directions": "passed"}

    pre = evidence()
    pre_extents = extents()
    assert "shared" not in pre_extents and "encoded" not in pre_extents
    worker_env = {**env, "STRATA_HOME": str(folder / "state"), "STRATA_CARGO_OUTPUTS": "1"}
    out(getattr(args, arm), "register", source, env=worker_env)
    return worker_env, evidence, pre, extents, pre_extents, edit_checks


def maintain(args, root, env, step, arm, gate=None):
    trace = root / f"worker-{step}.log"
    worker = getattr(args, arm)
    if gate is not None:
        env = {**env, "CARGO_BROWSER_GATE": str(gate)}
    stdout = subprocess.check_output(
        ["/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "2", "-n", "7", "/usr/bin/env",
         f"LD_PRELOAD={args.trace}", f"CARGO_BROWSER_TRACE={trace}", worker, "maintain"],
        env=env, text=True, timeout=180,
    )
    report, = [json.loads(line) for line in stdout.splitlines()]
    cargo = report["cargo_outputs"]["debug"]
    calls = []
    for line in trace.read_text().splitlines() if trace.exists() else []:
        start, end, result, status, accepted, src_off, dst_off, length, nice, ioprio, source, dest = line.split("\t")
        assert f"/{arm}/" in source and f"/{arm}/" in dest
        if "/target/debug/deps/" not in source:
            continue
        assert "/target/debug/deps/" in dest
        assert source.endswith(".rlib") and dest.endswith(".rlib")
        assert int(nice) == 15 and int(ioprio) == (2 << 13) | 7
        assert int(src_off) == int(dst_off)
        calls.append({"start_ns": int(start), "end_ns": int(end),
                      "return": int(result), "status": int(status),
                      "accepted_bytes": int(accepted), "submitted_bytes": int(length),
                      "offset": int(src_off), "nice": int(nice), "ioprio": int(ioprio),
                      "source": source.replace(str(root), "<trial>"),
                      "destination": dest.replace(str(root), "<trial>")})
    accepted = sum(r["accepted_bytes"] for r in calls if r["return"] == r["status"] == 0)
    assert accepted == cargo["bytes_accepted"]
    assert cargo["bytes_submitted"] <= 16 * MIB
    assert all(0 < r["submitted_bytes"] <= WINDOW for r in calls)
    assert cargo.get("large_max_window_bytes", 0) <= WINDOW
    return {"arm": arm, "calls": calls, "cargo_debug": cargo}


def measure_browser(args, root, env, url, token, rounds):
    env = {**env, "TMPDIR": args.chrome_tmp}
    fixtures = {arm: setup_backlog(args, root, env, arm) for arm in ORDERS[0]}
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
        gate = root / f"gate-{step}" if arm == "candidate" else None
        worker = pool.submit(maintain, args, root, fixtures[arm][0], step, arm, gate)
        timer = None
        if gate is not None:
            ready = gate.with_suffix(".ready")
            deadline = time.monotonic() + 120
            while not ready.exists() and not worker.done():
                if time.monotonic() >= deadline:
                    gate.touch()
                    raise RuntimeError("candidate never reached the first Cargo ioctl")
                time.sleep(.002)
            if ready.exists():
                timer = Timer(args.launch_delay, gate.touch)
        before = time.monotonic_ns()
        if timer is not None:
            timer.start()
        try:
            response = original(endpoint, data, method)
        finally:
            if timer is not None:
                timer.join()
        after = time.monotonic_ns()
        ms = response["value"]["ms"]
        duration = int(ms * 1e6)
        # This inner interval lies wholly inside the browser timer because
        # the browser timer itself lies wholly inside the HTTP round trip.
        lower, upper = after - duration + 1_000_000, before + duration - 1_000_000
        row = {"arm": arm, "ms": ms, "click_window_ns": [lower, upper]}
        outcome = worker.result()
        workers.append(outcome)
        successful = [call for call in outcome["calls"]
                      if call["return"] == call["status"] == 0 and call["accepted_bytes"]]
        row["intersecting_calls"] = sum(
            max(lower, call["start_ns"]) < min(upper, call["end_ns"])
            for call in successful
        )
        row["fully_inside_calls"] = sum(
            lower < call["start_ns"] and call["end_ns"] < upper for call in successful
        )
        row["fully_inside_4mib_calls"] = sum(
            lower < call["start_ns"] and call["end_ns"] < upper
            and call["accepted_bytes"] == WINDOW for call in successful
        )
        timings.append(row)
        return response

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open, "http", observe):
        cold, warm = thread_open.browser(args, root, env, url, token, rounds)
    assert len(timings) == len(workers) == rounds
    outcomes = {}
    for arm, (_, checks, pre, extents, pre_extents, edit_checks) in fixtures.items():
        post = checks()
        assert pre == post
        final_extents = extents()
        accepted = sum(entry["cargo_debug"]["bytes_accepted"] for entry in workers if entry["arm"] == arm)
        assert ("shared" in final_extents) == (arm == "candidate")
        assert "encoded" not in final_extents
        if arm == "control":
            assert not accepted and not any(row["calls"] for row in workers if row["arm"] == arm)
        else:
            assert accepted > WINDOW
        outcomes[arm] = {"content_checks": post, "pre_fiemap": pre_extents,
                         "post_fiemap": final_extents, "bytes_accepted": accepted, "edit_checks": edit_checks()}
    args.measurement = {
        "clicks": timings, "workers": workers, "cargo_fixtures": outcomes,
        "qualified_clicks": sum(row["intersecting_calls"] > 0 for row in timings),
        "whole_inside_4mib_calls": sum(row["fully_inside_4mib_calls"] for row in timings),
    }
    return cold, warm


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("t3", "candidate", "control", "trace", "scratch", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--launch-delay", type=float, default=.006)
    parser.add_argument("--artifacts", type=Path, nargs="+", required=True)
    a = parser.parse_args()
    for key in ("t3", "candidate", "control", "trace", "scratch"):
        setattr(a, key, getattr(a, key).resolve(strict=True))
    assert holdout.output("findmnt", "-n", "-o", "FSTYPE", "-T", a.scratch) == "btrfs"
    assert holdout.output("ip", "-br", "link").split()[0] == "lo"
    assert len(holdout.output("ip", "-br", "link").splitlines()) == 1
    a.artifacts = [path.resolve(strict=True) for path in a.artifacts]
    assert all(8 * MIB < path.stat().st_size <= 16 * MIB for path in a.artifacts)
    assert holdout.output(a.t3, "--version", timeout=90) == f"t3 v{EXPECTED_VERSION}"
    a.rust = a.candidate
    a.chromium = "/usr/bin/chromium"
    a.chromedriver = Path("/usr/bin/chromedriver")
    a.node = Path("/usr/bin/node")
    a.path = "/usr/bin:/bin"
    a.messages = 80
    a.rounds = CLICKS * 2
    result = {
        "state": "running", "filesystem": "btrfs", "kernel": platform.release(),
        "t3_version": EXPECTED_VERSION, "t3_sha256": holdout.sha(a.t3),
        "workers_sha256": {arm: holdout.sha(getattr(a, arm)) for arm in ORDERS[0]},
        "artifacts": {path.name: {"size": path.stat().st_size, "sha256": holdout.sha(path)} for path in a.artifacts},
        "runner_sha256": holdout.sha(__file__),
        "trace_source_sha256": holdout.sha(Path(__file__).with_name("trace.c")),
        "trace_binary_sha256": holdout.sha(a.trace),
        "clicks_per_arm": CLICKS, "messages_per_thread": a.messages,
        "candidate_alignment": "first Cargo syscall gated until WebDriver click request",
        "network": "private Linux network namespace with loopback only",
        "chromium": holdout.output(a.chromium, "--version"),
        "chromedriver": holdout.output(a.chromedriver, "--version").split(" (", 1)[0],
        "orders": ORDERS, "launch_delay_seconds": a.launch_delay, "worker_priority": "nice 15, best-effort I/O 7", "blocks": [],
    }

    def save():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)

    save()
    stock_service = holdout.service

    def wait_for_t3(url, process):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"T3 exited with code {process.returncode}")
            try:
                return thread_open.http(url)
            except OSError:
                time.sleep(.2)
        raise RuntimeError("T3 did not start within 120 seconds")


    def with_bash(command, log, cwd, env):
        return stock_service(command, log, cwd, {**env, "SHELL": "/bin/bash", "TMPDIR": a.chrome_tmp})

    try:
        for block in range(len(ORDERS)):
            a.block = block
            with (tempfile.TemporaryDirectory(prefix="browser-pair-", dir=a.scratch) as scratch,
                  tempfile.TemporaryDirectory(prefix="t3c-", dir="/tmp") as chrome_tmp):
                a.chrome_tmp = chrome_tmp
                load_before = os.getloadavg()
                with (patch.object(holdout, "browser", measure_browser),
                      patch.object(holdout, "service", with_bash),
                      patch.object(holdout, "wait", wait_for_t3)):
                    row = holdout.trial(a, Path(scratch), "stock")
                assert row["version"] == EXPECTED_VERSION
                for click in row["cold"] + row["warm"]:
                    click["href"] = "/fixture-" + str(click["thread"])
                peak_bound = sum(int(line.split()[0]) for line in
                                 holdout.output("du", "-sb", scratch, chrome_tmp).splitlines())
                assert peak_bound < 900 * MIB
                row.update(a.measurement, apparent_scratch_bytes=peak_bound, block=block + 1, order=ORDERS[block],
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
