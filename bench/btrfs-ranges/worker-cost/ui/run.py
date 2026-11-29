"""Measure packaged T3 warm clicks that overlap contemporary RC5 and candidate maintenance."""

import argparse
import fcntl
import os
import platform
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(BENCH / "results/t3-linux-5399/harness"),
                str(BENCH / "discovery-mount/leaf-markers/ui")]
from run import verify_package, VERSION
import qualify
import thread_open

BINARY_SHA = {
    "rc5": "096961d248a573a9ab6699cb38dd27043f178567911aa56dbf6152a48af43725",
    "candidate": "a87a0be6bc571142f930d7ec5b08c02ba56910fcbf7f5ad63015d08f0e990b82",
}
ORDERS = (("rc5", "candidate"), ("candidate", "rc5"))
WAVES = 6
CLICKS_PER_WAVE = 4
ROUNDS = WAVES * CLICKS_PER_WAVE
NS_PER_MS = 1_000_000


def backlog(root, env):
    watched = root / "watched"
    watched.mkdir()
    repo = watched / ".backlog"
    qualify.fixture(repo, 128, 128 * 1024, env["PATH"])
    paths = [repo]
    for index in range(4):
        target = watched / f"copy-{index}"
        qualify.output("/usr/bin/git", "-C", repo, "worktree", "add", "--quiet",
                       "--detach", target, env=env)
        paths.append(target)
    shared = [Path(f"d{i % 32}/f{i}") for i in range(0, 128, 2)]
    for target in paths[1:]:
        for rel in shared:
            with (repo / rel).open("rb") as source, (target / rel).open("r+b") as destination:
                fcntl.ioctl(destination, 0x40049409, source.fileno())
    assert len({tuple(qualify.extent(p / "d0/f0")) for p in paths}) == 1
    assert len({tuple(qualify.extent(p / "d1/f1")) for p in paths}) == len(paths)
    assert len({qualify.manifest(path) for path in paths}) == 1
    return watched, paths


def scan_state(state, watched):
    try:
        payload = json.loads((state / "discovery.json").read_text())
    except FileNotFoundError:
        return None
    return payload["scans"].get(str(watched))


def maintain(binary, watched, env):
    state = Path(env["STRATA_HOME"])
    previous = scan_state(state, watched)
    # Let the browser request start before launching the normal worker.
    time.sleep(.010)
    start, last_alive = None, None
    with subprocess.Popen(
        ["/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "3", binary, "maintain"],
        env=env, cwd=watched, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        exe = Path(f"/proc/{process.pid}/exe")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            observed_at = time.monotonic_ns()
            pid, wait_status, usage = os.wait4(process.pid, os.WNOHANG)
            if pid:
                process.returncode = os.waitstatus_to_exitcode(wait_status)
                break
            if start is None:
                try:
                    if exe.readlink() == binary:
                        start = time.monotonic_ns()
                except FileNotFoundError:
                    pass
            else:
                # A monotonic timestamp from before the successful alive
                # check stays strictly inside the process lifetime.
                last_alive = observed_at
            time.sleep(.002)
        else:
            process.kill()
            raise RuntimeError("maintenance exceeded 20 seconds")
        stdout, stderr = process.communicate()
        assert process.returncode == 0 and not stderr
    current = scan_state(state, watched)
    reports = [json.loads(line) for line in stdout.splitlines()]
    return dict(
        pid=process.pid, inner_ns=[start, last_alive],
        cursor_advanced=current is not None and current != previous,
        cpu_user_ms=usage.ru_utime * 1000, cpu_system_ms=usage.ru_stime * 1000,
        physical_bytes_accepted=sum(row.get("bytes_accepted", 0) for row in reports),
        non_idle_report=any(row["status"] != "idle" for row in reports),
        reports=reports,
    )


def qualify_click(click, process):
    lo, hi = click["inner_ns"]
    process_lo, process_hi = process["inner_ns"]
    if process_lo is None or process_hi is None:
        overlap = 0
    else:
        overlap = max(0, min(hi, process_hi) - max(lo, process_lo))
    click["overlap_ns"] = overlap
    if not overlap:
        click["classification"] = "overlap_unproven"
    elif process["physical_bytes_accepted"] > 0:
        click["classification"] = "sharing_call_overlap"
    else:
        click["classification"] = "no_accepted_bytes_overlap"


def trial(root, t3, binary):
    original_http = thread_open.http
    browser = qualify.browser
    evidence = {}

    def overlapping_browser(args, root, env, url, credential, _rounds):
        backlogs = []
        for index in range(WAVES):
            lane = root / f"backlog-{index}"
            lane.mkdir()
            watched, paths = backlog(lane, env)
            checksums = [qualify.manifest(path) for path in paths]
            worker_env = dict(env, STRATA_HOME=str(lane / "worker-state"))
            qualify.output(binary, "watch", watched, env=worker_env)
            before = json.loads(qualify.output(binary, "status", env=worker_env))
            assert before["registered"] == {}
            backlogs.append((watched, paths, checksums, worker_env))
        clicks, waves = [], []
        count, worker = -4, None

        def observe(url, data=None, method=None):
            nonlocal count, worker
            if not url.endswith("/execute/async"):
                return original_http(url, data, method)
            number = count
            count += 1
            if number < 0:
                return original_http(url, data, method)
            wave, step = divmod(number, CLICKS_PER_WAVE)
            if step == 0:
                watched, _, _, worker_env = backlogs[wave]
                worker = pool.submit(maintain, binary, watched, worker_env)
            start = time.monotonic_ns()
            response = original_http(url, data, method)
            stop = time.monotonic_ns()
            if "ms" not in response["value"]:
                return response
            ms = response["value"]["ms"]
            duration = int(ms * NS_PER_MS)
            # The measured browser interval is nested in the HTTP request.
            # Add the prior harness's 1 ms guard for timer rounding.
            clicks.append(dict(wave=wave, step=step, ms=ms, http_ns=[start, stop],
                               inner_ns=[stop-duration+NS_PER_MS, start+duration-NS_PER_MS]))
            if step == CLICKS_PER_WAVE - 1:
                process = worker.result()
                waves.append(dict(wave=wave, maintenance=process))
                for click in clicks[-CLICKS_PER_WAVE:]:
                    qualify_click(click, process)
            return response

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open, "http", observe):
            cold, warm = browser(args, root, env, url, credential, ROUNDS)
        assert len(clicks) == ROUNDS and len(waves) == WAVES
        assert [row["ms"] for row in warm] == [click["ms"] for click in clicks]
        for wave, (_, paths, checksums, worker_env) in zip(waves, backlogs):
            assert [qualify.manifest(path) for path in paths] == checksums
            assert all(not qualify.output("/usr/bin/git", "-C", path, "status", "--porcelain",
                                          env=env) for path in paths)
            after = json.loads(qualify.output(binary, "status", env=worker_env))
            assert after["registered"] == {str(paths[0] / ".git"): str(paths[0])}
            assert wave["maintenance"]["physical_bytes_accepted"] > 0
            wave.update(automatically_registered=True, verified_worktrees=len(paths) - 1,
                        backlog_checksums=checksums)
        evidence.update(waves=waves, clicks=clicks, browser_and_worktree_proof=True)
        return cold, warm

    with patch.object(qualify, "browser", overlapping_browser):
        result = qualify.trial(root, t3, None)
    assert result["server_version"] == VERSION
    result.update(evidence)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "t3-archive", "rc5", "candidate", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    t3, scratch = (p.resolve(strict=True) for p in (args.t3, args.scratch))
    binaries = {name: getattr(args, name).resolve(strict=True) for name in BINARY_SHA}
    assert qualify.output("findmnt", "-n", "-o", "FSTYPE", "-T", scratch) == "btrfs"
    for name, binary in binaries.items():
        assert qualify.sha(binary) == BINARY_SHA[name]
        assert qualify.output(binary, "--version") == "strata-worktrees 0.2.0-rc.5"
    t3_sha = verify_package(args.t3_archive, t3)
    record = dict(status="RUNNING", t3_version=VERSION, t3_sha256=t3_sha, binary_sha256=BINARY_SHA,
                  orders=ORDERS, filesystem="btrfs", kernel=platform.release(),
                  chromium=qualify.output("/usr/bin/chromium", "--version"),
                  git=qualify.output("/usr/bin/git", "--version"), logical_cpus=os.cpu_count(),
                  warm_clicks_per_profile=ROUNDS, waves_per_profile=WAVES, profiles=[])

    def checkpoint():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2) + "\n")
        temp.replace(args.output)

    checkpoint()
    for block, order in enumerate(ORDERS, start=1):
        for position, arm in enumerate(order, start=1):
            print(f"Block {block}, {arm}: starting", flush=True)
            with tempfile.TemporaryDirectory(prefix="t3-overlap-", dir=scratch) as folder:
                load_before = os.getloadavg()
                row = trial(Path(folder), t3, binaries[arm])
                row.update(block=block, position=position, arm=arm, load_before=load_before, load_after=os.getloadavg())
                record["profiles"].append(row)
                checkpoint()
                active = sum(c["classification"] == "sharing_call_overlap" for c in row["clicks"])
                print(f"Block {block}, {arm}: {active} proven active overlaps", flush=True)
    assert qualify.sha(t3) == t3_sha
    assert all(qualify.sha(b) == BINARY_SHA[arm] for arm, b in binaries.items())
    record["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
