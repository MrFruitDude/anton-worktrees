"""Measure packaged T3 warm clicks that overlap actual RC5 maintenance."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
from unittest.mock import patch

BENCH = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(BENCH / "results/t3-linux-5399/harness"),
                str(BENCH / "discovery-mount/leaf-markers/ui")]
from run import verify_package, VERSION
import qualify
import thread_open

RC5_ARCHIVE_SHA = "4d0b594220ee9384fb091442b3400edb7128a6f27829c5d9be14a637944957f1"
RC5_BINARY_SHA = "67ada5c38b606ea05c1dfe49b2dd55269e92edf008afa4c849babff390d0721a"
ORDERS = (("stock", "rc5"), ("rc5", "stock"))
WAVES = 9
CLICKS_PER_WAVE = 4
ROUNDS = WAVES * CLICKS_PER_WAVE
NS_PER_MS = 1_000_000


def backlog(root, env):
    watched = root / "watched"
    watched.mkdir()
    repo = watched / ".backlog"
    qualify.fixture(repo, 128, 65536, env["PATH"])
    paths = [repo]
    for index in range(4):
        target = watched / f"copy-{index}"
        qualify.output("/usr/bin/git", "-C", repo, "worktree", "add", "--quiet",
                       "--detach", target, env=env)
        paths.append(target)
    for group_index in range(24):
        group = watched / f"group-{group_index:02d}"
        group.mkdir()
        for leaf_index in range(16):
            (group / f"leaf-{leaf_index:02d}").mkdir()
    assert len({qualify.manifest(path) for path in paths}) == 1
    return watched, paths


def scan_state(state, watched):
    try:
        payload = json.loads((state / "discovery.json").read_text())
    except FileNotFoundError:
        return None
    return payload["scans"].get(str(watched))


def maintain(rc5, watched, env):
    state = Path(env["STRATA_HOME"])
    previous = scan_state(state, watched)
    # Let the browser request start before launching the normal worker.
    time.sleep(.018)
    start, last_alive = None, None
    with subprocess.Popen(
        ["/usr/bin/nice", "-n", "15", "/usr/bin/ionice", "-c", "3", rc5, "maintain"],
        env=env, cwd=watched, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        exe = Path(f"/proc/{process.pid}/exe")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            observed_at = time.monotonic_ns()
            if process.poll() is not None:
                break
            if start is None:
                try:
                    if exe.readlink() == rc5:
                        start = time.monotonic_ns()
                except FileNotFoundError:
                    pass
            else:
                # A monotonic timestamp from before the successful alive
                # check stays strictly inside the process lifetime.
                last_alive = observed_at
            time.sleep(.004)
        else:
            process.kill()
            raise RuntimeError("maintenance exceeded 20 seconds")
        stdout, stderr = process.communicate()
        assert process.returncode == 0 and not stderr
    current = scan_state(state, watched)
    reports = [json.loads(line) for line in stdout.splitlines()]
    return dict(
        inner_ns=[start, last_alive], cursor_before=previous, cursor_after=current,
        cursor_advanced=current is not None and current != previous,
        non_idle_report=any(row["status"] != "idle" for row in reports),
        reports=reports,
    )


def qualify_click(click, process):
    if process is None:
        click["classification"] = "stock"
        return
    lo, hi = click["inner_ns"]
    process_lo, process_hi = process["inner_ns"]
    if process_lo is None or process_hi is None:
        overlap = 0
    else:
        overlap = max(0, min(hi, process_hi) - max(lo, process_lo))
    click["overlap_ns"] = overlap
    if not overlap:
        click["classification"] = "overlap_unproven"
    elif process["cursor_advanced"] or process["non_idle_report"]:
        click["classification"] = "active_overlap"
    else:
        click["classification"] = "idle_overlap"


def trial(root, t3, rc5):
    original_http = thread_open.http
    browser = qualify.browser
    evidence = {}

    def overlapping_browser(args, root, env, url, credential, _rounds):
        watched, paths = backlog(root, env)
        checksums_before = [qualify.manifest(path) for path in paths]
        worker_env = dict(env, STRATA_HOME=str(root / "overlap-state"))
        if rc5:
            qualify.output(rc5, "watch", watched, env=worker_env)
            before = json.loads(qualify.output(rc5, "status", env=worker_env))
            assert before["registered"] == {}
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
            if rc5 and step == 0:
                worker = pool.submit(maintain, rc5, watched, worker_env)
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
                process = worker.result() if worker is not None else None
                waves.append(dict(wave=wave, maintenance=process))
                for click in clicks[-CLICKS_PER_WAVE:]:
                    qualify_click(click, process)
            return response

        with ThreadPoolExecutor(max_workers=1) as pool, patch.object(thread_open, "http", observe):
            cold, warm = browser(args, root, env, url, credential, ROUNDS)
        assert len(clicks) == ROUNDS and len(waves) == WAVES
        assert [row["ms"] for row in warm] == [click["ms"] for click in clicks]
        assert [qualify.manifest(path) for path in paths] == checksums_before
        assert all(not qualify.output("/usr/bin/git", "-C", path, "status", "--porcelain",
                                      env=env) for path in paths)
        evidence.update(waves=waves, clicks=clicks, backlog_checksums=checksums_before)
        if rc5:
            after = json.loads(qualify.output(rc5, "status", env=worker_env))
            common, = after["registered"]
            assert common == str(paths[0] / ".git")
            evidence["automatically_registered"] = True
        return cold, warm

    with patch.object(qualify, "browser", overlapping_browser):
        result = qualify.trial(root, t3, None)
    assert result["server_version"] == VERSION
    result.update(evidence)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "t3-archive", "rc5", "rc5-archive", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    t3, rc5, scratch = (p.resolve(strict=True) for p in (args.t3, args.rc5, args.scratch))
    assert qualify.output("findmnt", "-n", "-o", "FSTYPE", "-T", scratch) == "btrfs"
    assert qualify.sha(args.rc5_archive) == RC5_ARCHIVE_SHA
    with tarfile.open(args.rc5_archive, "r:gz") as source, source.extractfile("strata-worktrees") as member:
        assert hashlib.file_digest(member, "sha256").hexdigest() == RC5_BINARY_SHA
    assert qualify.sha(rc5) == RC5_BINARY_SHA
    assert qualify.output(rc5, "--version") == "strata-worktrees 0.2.0-rc.5"
    t3_sha = verify_package(args.t3_archive, t3)
    record = dict(status="RUNNING", t3_version=VERSION, t3_sha256=t3_sha,
                  rc5_archive_sha256=RC5_ARCHIVE_SHA, rc5_sha256=RC5_BINARY_SHA,
                  orders=ORDERS, filesystem="btrfs", warm_clicks_per_profile=ROUNDS,
                  profiles=[])

    def checkpoint():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2) + "\n")
        temp.replace(args.output)

    checkpoint()
    for block, order in enumerate(ORDERS, start=1):
        for position, arm in enumerate(order, start=1):
            print(f"Block {block}, {arm}: starting", flush=True)
            with tempfile.TemporaryDirectory(prefix="t3-overlap-", dir=scratch) as folder:
                row = trial(Path(folder), t3, rc5 if arm == "rc5" else None)
                row.update(block=block, position=position, arm=arm)
                record["profiles"].append(row)
                checkpoint()
                active = sum(c["classification"] == "active_overlap" for c in row["clicks"])
                print(f"Block {block}, {arm}: {active} proven active overlaps", flush=True)
    assert qualify.sha(t3) == t3_sha and qualify.sha(rc5) == RC5_BINARY_SHA
    record["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
