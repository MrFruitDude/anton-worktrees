"""Use the packaged T3 RPC runner, changing only the disposable test adapter."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import checks
import measured
from measure import read_spans

GIT = "/opt/homebrew/bin/git"
NORMAL_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def status_trace(path):
    events = [json.loads(s) for s in path.read_text().splitlines()]
    (parent,) = [
        r
        for r in events
        if r.get("event") == "start" and "status" in r["argv"] and "/" not in r["sid"]
    ]
    session = [r for r in events if r["sid"] == parent["sid"]]
    counters = {e["key"]: e["value"] for e in session if e.get("event") == "data"}
    new = counters.get("extension/fsmn/write/token")
    old = counters.get("extension/fsmn/read/token")
    return {
        "refresh_scans": counters.get("refresh/sum_scan"),
        "refresh_lstat": counters.get("refresh/sum_lstat"),
        "monitor_invalidated": counters.get("query/trivial-response") == "1",
        "same_daemon": new.rsplit(":", 1)[0] == old.rsplit(":", 1)[0]
        if old and new
        else None,
        "child_commands": [
            e["argv"][-2:]
            for e in session
            if e.get("event") == "child_start"
            and "fsmonitor--daemon" in e.get("argv", [])
        ],
        "monitor_regions_ms": [
            round(e["t_rel"] * 1000, 2)
            for e in session
            if e.get("event") == "region_leave" and e.get("category") == "fsm_client"
        ],
    }


def validate_after_edit(row, arm, head, cases):
    # The intentional in-place edit can split one APFS clone even after its
    # original byte is restored. Record that path on both sides of the edit.
    assert (
        row["fixture_sha256"] == checks.FIXTURE_MANIFEST
        and row["fixture_tree"] == checks.FIXTURE_TREE
    )
    assert row["head"] == head and row["regular_files"] == checks.FILES
    assert row["readback_setting"] is (arm == "builtin")
    assert len(row["creates"]) == 4 and len(cases) == 3
    for i, request in enumerate(row["creates"]):
        hit = arm != "stock" and i > 0
        assert request["cache_published_before"] is hit
        assert request["branch"] == f"bench-{i}" and request["status"] == ""
        assert request["checksum"] == checks.FIXTURE_MANIFEST
        shared = request["storage"]["cache_payload_shared_by_checkout"][i]
        if i:
            case = cases[i - 1]
            assert case["shared_before_edit"] is hit
            assert shared == (
                checks.FILES - 1 + int(case["shared_after_restore"]) if hit else 0
            )
        else:
            assert shared == 0
        request["observed_cache_hit"] = hit


@contextmanager
def profile_folder(args):
    if args.apfs_device:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "direct"))
        from device_trial import image_profile

        with image_profile() as profile:
            yield profile
    else:
        with tempfile.TemporaryDirectory(dir=args.scratch) as folder:
            yield Path(folder), None


def main():
    p = argparse.ArgumentParser()
    for name in ("t3", "rust", "fixture-repo", "proof", "output", "scratch"):
        p.add_argument("--" + name, type=lambda x: Path(x).resolve(), required=True)
    p.add_argument("--rebuilt-anton", type=lambda x: Path(x).resolve())
    p.add_argument("--parallel-anton", type=lambda x: Path(x).resolve())
    p.add_argument("--direct-token", type=lambda x: Path(x).resolve())
    p.add_argument("--notify", type=lambda x: Path(x).resolve())
    p.add_argument("--watcher", type=lambda x: Path(x).resolve())
    p.add_argument("--apfs-device", action="store_true")
    p.add_argument("--browser-assets", type=lambda x: Path(x).resolve())
    p.add_argument("--immediate-edit", action="store_true")
    p.add_argument("--status-trace", action="store_true")
    p.add_argument("--client-monitor", action="store_true")
    p.add_argument(
        "--orders", default="service,builtin,release;release,builtin,service"
    )
    a = p.parse_args()
    a.node, a.path = Path("/opt/homebrew/bin/node"), NORMAL_PATH
    a.messages, a.mixed, a.skip_browser, a.sample_mtime, a.repeats = (
        80,
        False,
        True,
        False,
        4,
    )
    if a.browser_assets:
        if a.apfs_device or a.immediate_edit:
            p.error("run browser timings separately from device and edit controls")
        a.skip_browser = False
        a.rounds = 16
        a.chromium = str(
            a.browser_assets
            / "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
        )
        a.chromedriver = a.browser_assets / "chromedriver-mac-arm64/chromedriver"
    assert measured.sha(a.t3) == checks.SHA256["t3"]
    result = {
        "t3_sha256": measured.sha(a.t3),
        "anton_sha256": measured.sha(a.rust),
        "status": "RUNNING",
        "client_monitor": a.client_monitor,
        "profiles": [],
    }
    if a.browser_assets:
        result["browser"] = {
            "chrome": measured.output(a.chromium, "--version"),
            "driver": measured.output(a.chromedriver, "--version"),
        }
    assert (
        result["anton_sha256"]
        == "9df7c7412c5bd1b185e5dccf791e13247bc976107e2fd3fbbf603a1d2c05cb31"
    )
    head = measured.output(GIT, "-C", a.fixture_repo, "rev-parse", "HEAD")
    if a.client_monitor and "release" in a.orders.split(";")[0].split(","):
        raise ValueError(
            "the released adapter declines a monitor-enabled repo; compare service and builtin"
        )
    release = a.rust
    candidates = {"rebuilt": a.rebuilt_anton, "parallel": a.parallel_anton}
    result["candidate_sha256"] = {
        route: measured.sha(path) for route, path in candidates.items() if path
    }
    for block, order in enumerate(a.orders.split(";")):
        for route in order.split(","):
            if route in candidates and candidates[route] is None:
                p.error(f"{route} requires --{route}-anton")
            a.rust = candidates.get(route, release)
            a.use_direct = route in ("direct", "inline", "rebuilt", "parallel")
            a.variant = "service" if a.use_direct else route
            a.inline = route in ("inline", "rebuilt", "parallel")
            if a.inline and (a.notify is None or not a.notify.is_file()):
                raise ValueError("inline route requires a compiled --notify client")
            if a.use_direct and (
                a.direct_token is None or not a.direct_token.is_file()
            ):
                raise ValueError(
                    "direct route requires a compiled --direct-token client"
                )
            arm = (
                "builtin"
                if a.variant in ("builtin", "resident", "watcher")
                else "anton"
            )
            if a.variant == "stock":
                arm = "stock"
            a.edit_cases = []
            with profile_folder(a) as (root, sample):
                try:
                    row = measured.trial(a, root, arm, None)
                    print(
                        "warm receipts",
                        route,
                        row["warm_command_output"],
                        flush=True,
                    )
                    if a.immediate_edit:
                        validate_after_edit(row, arm, head, a.edit_cases)
                    else:
                        checks.validate(row, arm, head)
                    proof_edit = checks.check_edit(GIT, root, a.path)
                    peer = root / "profile/worktrees/fixture"
                    (wt,) = [
                        w
                        for w in peer.iterdir()
                        if measured.output(GIT, "-C", w, "branch", "--show-current")
                        == "bench-3"
                    ]
                    file = wt / proof_edit["file"]
                    previous = file.stat()
                    with file.open("r+b") as stream:
                        initial = stream.read(1)
                        stream.seek(0)
                        stream.write(bytes([initial[0] ^ 1]))
                    os.utime(file, ns=(previous.st_atime_ns, previous.st_mtime_ns))
                    assert file.stat().st_mtime_ns == previous.st_mtime_ns
                    edit_status = {}
                    for context in (
                        [True, False] if a.variant in ("token", "service") else [False]
                    ):
                        config = ["-c", "core.fsmonitor=true"] if context else []
                        seen = subprocess.check_output(
                            [
                                GIT,
                                "-C",
                                wt,
                                *config,
                                "--no-optional-locks",
                                "status",
                                "--porcelain",
                                "--untracked-files=no",
                            ],
                            env={
                                "PATH": NORMAL_PATH,
                                "HOME": str(root / "home"),
                                "GIT_CONFIG_NOSYSTEM": "1",
                            },
                        )
                        edit_status["monitor" if context else "default"] = (
                            seen == (" M " + proof_edit["file"] + "\n").encode()
                        )
                    if a.variant in ("token", "service"):
                        assert all(edit_status.values()), edit_status
                    events = [
                        json.loads(s)
                        for s in (root / "events.jsonl").read_text().splitlines()
                    ]
                    handoffs = (
                        [
                            json.loads(s)
                            for s in (root / "handoff.jsonl").read_text().splitlines()
                        ]
                        if a.variant in ("token", "service")
                        else []
                    )
                    if a.variant in ("token", "service"):
                        assert len(handoffs) == 3 and all(
                            h["installed"] for h in handoffs
                        )
                    if a.use_direct:
                        assert all(
                            h["token_query"]["source"] == "socket" for h in handoffs
                        ), "direct token query fell back to Git"
                    stats = {}
                    for entry in events:
                        if entry.get("key") in (
                            "extension/fsmn/read/token",
                            "extension/fsmn/write/token",
                            "query/trivial-response",
                        ) or (
                            entry.get("event") == "start"
                            and "--force-write-index" in entry.get("argv", [])
                        ):
                            stats.setdefault(entry["sid"], {})[
                                entry.get("key", "refresh")
                            ] = entry.get("value", True)
                    monitor_epochs = []
                    for record in stats.values():
                        if not record.get("refresh"):
                            continue
                        issued = record.get("extension/fsmn/read/token")
                        returned = record.get("extension/fsmn/write/token")
                        monitor_epochs.append(
                            {
                                "had_token": bool(issued),
                                "wrote_token": bool(returned),
                                "same_daemon": issued.rsplit(":", 1)[0]
                                == returned.rsplit(":", 1)[0]
                                if issued and returned
                                else None,
                                "full_invalidation": record.get(
                                    "query/trivial-response"
                                )
                                == "1",
                            }
                        )
                    requests = []
                    for r in row["creates"]:
                        requests.append(
                            {
                                "index": r["index"],
                                "rpc_ms": r["ms"],
                                "status_ms": r["first_status_ms"],
                                "verified_hit": r["observed_cache_hit"],
                                "refresh": read_spans(
                                    events, r["start_us"], r["end_us"]
                                ),
                            }
                        )
                    if a.status_trace:
                        for request in requests:
                            request["status_trace"] = status_trace(
                                root / f"status-{request['index']}.jsonl"
                            )
                    result["profiles"].append(
                        {
                            "block": block,
                            "arm": route,
                            "requests": requests,
                            "readiness_ms": row[
                                "after_first_response_to_cache_observed_ms"
                            ],
                            "handoffs": handoffs,
                            "monitor_epochs": monitor_epochs,
                            "warm_receipts": row["warm_command_output"],
                            "restored_mtime_detected": edit_status,
                            "final_file_allocation": row["creates"][-1]["storage"],
                            "full_fixture_verified": True,
                            "independent_edit_verified": True,
                        }
                    )
                    if a.variant == "resident":
                        rows = [
                            json.loads(line)
                            for line in (root / "resident.jsonl")
                            .read_text()
                            .splitlines()
                        ]
                        assert len({row["worktree"] for row in rows}) == 4 and all(
                            row["running"] for row in rows
                        ), rows
                        result["profiles"][-1]["monitor_starts"] = rows
                    if a.immediate_edit:
                        assert len(a.edit_cases) == 3
                        result["profiles"][-1]["immediate_edits"] = a.edit_cases
                    if a.browser_assets:
                        for label, count in [("cold", 4), ("warm", a.rounds)]:
                            assert len(row[label]) == count
                            result["profiles"][-1][label + "_opens"] = [
                                {"thread": obs["thread"], "ms": obs["ms"]}
                                for obs in row[label]
                            ]
                    if a.variant == "watcher":
                        log = root / "watcher.jsonl"
                        result["profiles"][-1]["watcher_events"] = (
                            [json.loads(row) for row in log.read_text().splitlines()]
                            if log.exists()
                            else []
                        )
                    a.output.write_text(json.dumps(result, indent=2) + "\n")
                    print(
                        block,
                        route,
                        [round(r["rpc_ms"]) for r in requests],
                        flush=True,
                    )
                finally:
                    if a.variant in ("resident", "watcher", "service") and getattr(
                        a, "service", None
                    ):
                        a.service.terminate()
                        a.service.wait(timeout=10)
                    home = (
                        root.parent.parent / "home" if a.apfs_device else root / "home"
                    )
                    provider_sockets = home.glob(
                        ".codex/.tmp/plugins-clone-*/.git/fsmonitor--daemon.ipc"
                    )
                    for wt in [
                        root / "fixture",
                        *(root / "profile/worktrees/fixture").glob("*"),
                        *(
                            sock.parent.parent
                            for sock in provider_sockets
                            if sock.is_socket()
                        ),
                    ]:
                        if wt.is_dir():
                            subprocess.run(
                                [GIT, "-C", wt, "fsmonitor--daemon", "stop"],
                                capture_output=True,
                                check=False,
                                timeout=10,
                            )
                    if sample is not None:
                        if sys.exc_info()[0] is None:
                            result["profiles"][-1]["device"] = sample(arm)
                            a.output.write_text(json.dumps(result, indent=2) + "\n")
                    elif (root / "anton").exists():
                        subprocess.run(
                            [a.rust, "clear-seeds"],
                            env={
                                **os.environ,
                                "STRATA_HOME": str(root / "anton"),
                                "HOME": str(root / "home"),
                                "PATH": NORMAL_PATH,
                            },
                            capture_output=True,
                            check=True,
                            timeout=30,
                        )
    result["status"] = "COMPLETE"
    a.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
