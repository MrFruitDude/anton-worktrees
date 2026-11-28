"""Measure browser clicks while a private, low-priority Btrfs worker runs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from pathlib import Path
import re
import tempfile
import time
from unittest.mock import patch

import thread_open
import thread_open_holdout as holdout

ORDERS = (("stock", "busy", "idle"), ("busy", "idle", "stock"), ("idle", "stock", "busy"))
WAVES = 3
CLICKS = 4
NS = 1_000_000_000


def backlog(args, root, env, arm):
    base = root / arm
    base.mkdir()
    repo = base / "backlog"
    holdout.fixture(repo, 128, 65536, args.path)
    paths = [repo]
    for i in range(4):
        dest = base / f"copy-{i}"
        holdout.output("git", "-C", repo, "worktree", "add", "--quiet", "--detach", dest, env=env)
        for index in range(128):
            with (dest / f"d{index % 32}" / f"f{index}").open("r+b") as stream:
                stream.seek(8192)
                stream.write(bytes([10+i]) * 32)
        holdout.output("git","-C",dest,"-c","user.name=Fixture","-c","user.email=test@example.invalid","commit","-qam","revision",env=env)
        paths.append(dest)
    worker_env = dict(env, STRATA_HOME=str(base / "state"))
    holdout.output(args.rust, "register", repo, env=worker_env)
    if arm == "idle":
        for _ in range(150):
            report = json.loads(holdout.output("nice", "-n", "15", "ionice", "-c", "3",
                                               args.rust, "maintain", env=worker_env))
            if report["status"] == "idle":
                break
        assert report["status"] == "idle"
    return worker_env, paths


def clock_offset():
    before = time.monotonic_ns()
    wall = time.time_ns()
    after = time.monotonic_ns()
    return before-wall, after-wall


def seconds_ns(seconds):
    return int(Decimal(seconds)*NS)


def maintain(args, root, env, wave):
    # Give the first click time to reach Chromium, including on an idle pass.
    time.sleep(.035)
    trace = root / f"worker-{wave}.log"
    before = clock_offset()
    report = json.loads(holdout.output(
        args.strace, "--seccomp-bpf", "-f", "--always-show-pid",
        "--absolute-timestamps=unix,ns", "--syscall-times=ns", "-e",
        "trace=execve,exit_group,ioctl,setpriority,ioprio_set", "-o", trace,
        "/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "3", args.rust, "maintain", env=env))
    after = clock_offset()
    offset_lo, offset_hi = min(before[0], after[0]), max(before[1], after[1])
    assert offset_hi-offset_lo < 500_000, "Wall and monotonic clocks diverged"
    offset = (offset_lo+offset_hi)//2
    # 1 ms extra uncertainty for trace timestamping and realtime clock slew.
    uncertainty = offset_hi-offset_lo+1_000_000
    lines = trace.read_text().splitlines()
    def stamp(line):
        return seconds_ns(line.split()[1])+offset
    def duration(line):
        return seconds_ns(re.search(r"<([0-9.]+)>$", line)[1])
    start, = [line for line in lines if f'execve("{args.rust}"' in line and " = 0 <" in line]
    pid = start.split()[0]
    events = [line for line in lines if line.startswith(pid+" ")]
    nice, = [line for line in events if "setpriority(PRIO_PROCESS, 0, 15) = 0" in line]
    ioprio, = [line for line in events if "ioprio_set(" in line and "IOPRIO_CLASS_IDLE" in line and " = 0 " in line]
    stop, = [line for line in events if "exit_group(0)" in line]
    ios = []
    for line in events:
        if "FIDEDUPERANGE" not in line or "status=0" not in line or ") = 0 " not in line:
            continue
        size = int(re.search(r"bytes_deduped=(\d+)", line)[1])
        if size:
            ios.append([stamp(line), stamp(line)+duration(line), size])
    assert report["bytes_accepted"] == 0
    assert sum(row[2] for row in ios) == report["partial"]["bytes_accepted"]
    return dict(start_ns=stamp(start)+duration(start), end_ns=stamp(stop),
                offset_bounds_ns=[offset_lo,offset_hi], uncertainty_ns=uncertainty,
                successful_dedup=ios, report=report, priority_evidence=[nice.split(" ",2)[2],ioprio.split(" ",2)[2]])


def overlapping_browser(args, root, env, url, credential, rounds):
    order = ORDERS[args.block]
    states = {arm:backlog(args, root, env, arm) for arm in ("busy","idle")}
    waves, clicks = [], []
    original = thread_open.http
    count = -4  # Four cold opens are outside the measurement.
    worker = None
    guard = 1_000_000

    def observe(url, data=None, method=None):
        nonlocal count, worker
        if not url.endswith("/execute/async"):
            return original(url, data, method)
        n = count
        count += 1
        if n < 0:
            return original(url, data, method)
        wave, step = divmod(n, CLICKS)
        arm = order[wave//WAVES]
        if step == 0 and arm != "stock":
            worker = pool.submit(maintain, args, root, states[arm][0], wave)
        before = time.monotonic_ns()
        response = original(url, data, method)
        after = time.monotonic_ns()
        ms = response["value"]["ms"]
        length = int(ms*1e6)
        # A click of duration D nested in the HTTP interval [A,B] must include
        # [B-D,A+D]. Keep an extra millisecond at each end for browser rounding.
        clicks.append(dict(arm=arm, wave=wave%WAVES, click=step, ms=ms,
                           http_ns=[before,after], inner_ns=[after-length+guard,before+length-guard]))
        if step == CLICKS-1:
            trace = worker.result() if worker is not None else None
            worker = None
            waves.append(dict(arm=arm, wave=wave%WAVES, trace=trace))
            for click in clicks[-CLICKS:]:
                lo, hi = click["inner_ns"]
                click["process_overlap"] = False
                click["dedup_calls_inside"] = 0
                if trace and hi>lo:
                    error = trace["uncertainty_ns"]
                    click["process_overlap"] = min(hi,trace["end_ns"]-error)>max(lo,trace["start_ns"]+error)
                    click["dedup_calls_inside"] = sum(lo < s-error and e+error < hi
                                                      for s,e,_ in trace["successful_dedup"])
        return response

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open,"http",observe):
        cold, warm = thread_open.browser(args, root, env, url, credential, rounds)
    assert len(waves)==WAVES*len(order) and len(clicks)==rounds
    checksums = {}
    for arm, (_, paths) in states.items():
        checksums[arm] = [holdout.manifest(path) for path in paths]
        assert all(not holdout.output("git","-C",p,"status","--porcelain",env=env) for p in paths)
    assert checksums["busy"] == checksums["idle"] and len(set(checksums["busy"])) == 5
    args.observation = dict(waves=waves, clicks=clicks, backlog_checksums=checksums,
                            backlog_status="clean")
    return cold, warm


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for flag in ("rust","metadata","t3","chromedriver","node","strace","scratch","output"):
        p.add_argument("--"+flag,type=Path,required=True)
    p.add_argument("--chromium",required=True)
    args=p.parse_args()
    args.path="/usr/bin:/bin"
    args.rust=args.rust.resolve(strict=True)
    args.scratch=args.scratch.resolve(strict=True)
    args.rounds=len(ORDERS[0])*WAVES*CLICKS
    args.messages=80
    assert holdout.output("findmnt","-n","-o","FSTYPE","-T",args.scratch)=="btrfs"
    meta=json.loads(args.metadata.read_text())
    assert holdout.sha(args.rust) == meta["binary_sha256"]
    result=dict(status="RUNNING",source=meta,orders=ORDERS,rounds=args.rounds,blocks=[],
                kernel=holdout.platform.release(),host=holdout.platform.node(),filesystem="btrfs",
                chromium=holdout.output(args.chromium,"--version"),
                sha256={k:holdout.sha(getattr(args,k)) for k in ("rust","strace","t3","node","chromedriver")},
                holdout_runner_sha256=holdout.sha(holdout.__file__),runner_sha256=holdout.sha(__file__))
    def save():
        temp=args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(result,indent=2)+"\n");temp.replace(args.output)
    save()
    for i,order in enumerate(ORDERS):
        args.block=i
        with tempfile.TemporaryDirectory(prefix="overlap-",dir=args.scratch) as directory:
            with patch.object(holdout,"browser",overlapping_browser):
                try:
                    row=holdout.trial(args,Path(directory),"stock")
                except Exception as exc:
                    result.update(status="FAILED",failed_block=i+1,error=type(exc).__name__)
                    save()
                    raise
            row.update(args.observation,block=i+1,order=order)
            result["blocks"].append(row)
            save()
            print(i+1,{arm:sum(c["dedup_calls_inside"]>0 for c in row["clicks"] if c["arm"]==arm)
                       for arm in order},flush=True)
    assert all(any(c["dedup_calls_inside"] for c in b["clicks"]) for b in result["blocks"])
    result["status"]="PASS"
    save()


if __name__=="__main__":
    main()
