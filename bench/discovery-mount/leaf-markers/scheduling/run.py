#!/usr/bin/env python3
"""Trace Git process overlap during packaged Linux checkout RPCs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

HERE = Path(__file__).resolve().parent
RPC = HERE.parents[2] / "rpc.mjs"
GIT = shutil.which("git")


def parse_trace(path):
    table = {}
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            if line.startswith('{"event"'):
                raise
            continue
        key = row["sid"]
        process = table.setdefault(key, {"sid": key})
        event = row["event"]
        if event == "start":
            process["start"] = datetime.fromisoformat(row["time"]).timestamp()
            process["args"] = row["argv"][1:]
        elif event == "cmd_ancestry":
            process["ancestry"] = row["ancestry"]
        elif event == "def_repo":
            process["repo"] = Path(row["worktree"])
        elif event == "exit":
            process["end"] = datetime.fromisoformat(row["time"]).timestamp()
            process["exit"] = row["code"]

    commands = ("status", "diff-index", "update-index", "worktree")
    result = []
    for process in table.values():
        args = process.get("args", [])
        verb = next((verb for verb in commands if verb in args), None)
        if verb and "end" in process:
            kind = verb
            if verb == "update-index":
                if "--force-write-index" not in args:
                    continue
                kind = "forced-refresh"
            if verb == "worktree" and "add" not in args:
                continue
            process["kind"] = kind
            process["git_pid"] = int(process["sid"].rsplit("-P", 1)[1], 16)
            result.append(process)
    return sorted(result, key=lambda process: process["start"])


def overlap_ms(left, right):
    return max(0, (min(left["end"], right["end"]) - max(left["start"], right["start"])) * 1000)


def trial(args, base, limit=None):
    home, tmp = base / "home", base / "tmp"
    home.mkdir()
    tmp.mkdir()
    trace = base / "trace.jsonl"
    trace.touch()
    profile, repo = base / "profile", base / "fixture"
    env = dict(HOME=str(home), PATH=os.defpath, LANG="C", LC_ALL="C", TMPDIR=str(tmp),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, DO_NOT_TRACK="1",
               SHELL="/bin/sh", GIT_TRACE2_EVENT=str(trace))
    subprocess.run([GIT, "clone", "-q", "-b", "main", args.bundle, repo], env=env, check=True)
    bare_env = dict(env)
    bare_env.pop("GIT_TRACE2_EVENT")

    def native(folder, *command):
        return subprocess.check_output([GIT, "-C", folder, *command], env=bare_env, text=True).strip()

    head = native(repo, "rev-parse", "HEAD")
    tracked = native(repo, "ls-files").splitlines()
    assert len(tracked) == 6001
    assert head == "81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974"
    # Exercise dirty status and numstat on the source while retaining a clean committed checkout.
    for rel in tracked[::5]:
        with (repo / rel).open("ab") as stream:
            stream.write(b"\n")
    dirty = native(repo, "status", "--porcelain=v1", "-uno")
    assert len(dirty.splitlines()) == 1201

    # Direct, simultaneous native commands on the dirty source calibrate the overlap detector.
    native_status = [GIT, "--no-optional-locks", "-C", repo, "status", "--porcelain=v1", "-uno"]
    native_diff = [GIT, "--no-optional-locks", "-C", repo, "diff-index", "-M", "--numstat", "HEAD", "--"]
    control_children = [
        subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL)
        for cmd in (native_status, native_diff)
    ]
    assert all(process.wait(timeout=30) == 0 for process in control_children)
    controls = {p["git_pid"]: p for p in parse_trace(trace)}
    control_pair = [controls[p.pid] for p in control_children]
    positive = overlap_ms(*control_pair)
    assert positive > 0

    gate_trace = base / "gate.jsonl"
    if limit:
        shim = base / "shim"
        shim.mkdir()
        shutil.copyfile(HERE / "git-limiter.py", shim / "git")
        (shim / "git").chmod(0o755)
        env.update(PATH=str(shim) + os.pathsep + env["PATH"],
                   T3_SCHED_NATIVE_GIT=GIT, T3_SCHED_SOURCE=str(repo),
                   T3_SCHED_LOCK=str(base / "source-reader.lock"),
                   T3_SCHED_LIMIT=limit, T3_SCHED_GATE_TRACE=str(gate_trace))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (base / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [args.t3, "--host", "127.0.0.1", "--port", str(port),
             "--base-dir", profile, "--no-browser", "--auto-bootstrap-project-from-cwd",
             "--log-level", "error"],
            cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True,
        )
    try:
        endpoint = f"http://127.0.0.1:{port}/.well-known/t3/environment"
        for _ in range(150):
            try:
                with urllib.request.urlopen(endpoint, timeout=1) as response:
                    descriptor = json.load(response)
                break
            except OSError:
                assert server.poll() is None
                time.sleep(0.1)
        else:
            raise RuntimeError("isolated server did not start")
        version = descriptor["serverVersion"]
        assert version.endswith(".5452")
        token = subprocess.check_output(
            [args.t3, "auth", "session", "issue", "--base-dir", profile,
             "--scope", "source-control:write",
             "--scope", "filesystem:read", "--scope", "orchestration:read", "--ttl", "10m", "--token-only"],
            env=bare_env, text=True,
        ).strip()

        def rpc(tag, payload):
            result = subprocess.run(
                [args.node, RPC], env=bare_env, check=True, text=True, capture_output=True,
                input=json.dumps(dict(port=port, token=token, tag=tag, payload=payload)),
                timeout=50,
            )
            response = json.loads(result.stdout)
            if response["_tag"] != "Success":
                raise RuntimeError(f"{tag} failed: {response.get('cause')}")
            return response.get("value")

        windows = []
        jobs = []
        time.sleep(0.8)
        arms = (True,) * 3 if limit else (False,) * 4 + (True,) * 4
        for n, assisted in enumerate(arms):
            branch = f"bench-{n}"
            stop = threading.Event()
            submissions = []

            def load():
                while not stop.is_set():
                    start = time.time()
                    response = rpc("vcs.refreshStatus", {"cwd": str(repo), "localOnly": True})
                    submissions.append({"start": start, "end": time.time()})
                    assert response is not None
                    if limit:
                        return

            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(load) for _ in range(2)] if assisted else []
                started = time.time()
                try:
                    response = rpc("vcs.createWorktree", {
                        "cwd": str(repo), "refName": "main", "newRefName": branch, "path": None,
                    })
                    finished = time.time()
                finally:
                    stop.set()
                for task in tasks:
                    task.result()
            checkout = Path(response["worktree"]["path"]).resolve(strict=True)
            assert checkout.is_relative_to(profile)
            assert native(checkout, "branch", "--show-current") == branch
            assert native(checkout, "rev-parse", "HEAD") == head
            assert native(checkout, "status", "--porcelain=v1") == ""
            loaded_until = max((rpc["end"] for rpc in submissions), default=finished)
            windows.append(dict(branch=branch, assisted=assisted, start=started, end=finished,
                                checkout=checkout, loaded_until=loaded_until,
                                observed_status_completions=len(submissions)))
            jobs.extend(submissions)
            time.sleep(1.15)
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            server.wait(timeout=20)

    traced = parse_trace(trace)
    status = [p for p in traced if p["kind"] in ("status", "diff-index") and p.get("repo") == repo]
    baseline = windows[0]["start"]
    output_rows = []
    for request in windows:
        start, end, path = (request[key] for key in ("start", "end", "checkout"))
        foreground = [
            row for row in traced if row["kind"] == "forced-refresh" and row.get("repo") == path
            and start <= row["start"] and row["end"] <= end
        ]
        assert foreground, request["branch"]
        candidate = [
            row for row in status if row["start"] >= start - 0.2
            and row["start"] <= end + 0.4
        ]
        same_worktree = [
            row for row in traced if row["kind"] in ("status", "diff-index")
            and row.get("repo") == path and row["start"] < end and row["end"] >= start
        ]
        def describe(row):
            return dict(pid=row["git_pid"], kind=row["kind"], exit=row["exit"],
                        ancestry=row.get("ancestry", []),
                        repo="source" if row.get("repo") == repo else "fresh-checkout",
                        begin_ms=round((row["start"] - start) * 1000, 3),
                        end_ms=round((row["end"] - start) * 1000, 3),
                        overlap_with_foreground_ms=round(max(
                            overlap_ms(row, refresh) for refresh in foreground
                        ), 3))
        output_rows.append(dict(
            branch=request["branch"], independent_status_rpc_load=request["assisted"],
            since_first_request_ms=round((start - baseline) * 1000, 3),
            duration_ms=round((end - start) * 1000, 3),
            external_status_rpc_completions=sum(start <= job["end"] <= end for job in jobs),
            submitted_status_rpcs_completed=request["observed_status_completions"],
            ms_to_create_and_all_assisted_status_responses=round(
                (max(end, request["loaded_until"]) - start) * 1000, 3
            ),
            foreground_refresh=[describe(p) for p in foreground],
            nearby_source_status_or_diff=[describe(p) for p in candidate],
            same_worktree_status_or_diff=[describe(p) for p in same_worktree],
            overlaps_between_source_status_and_diff=sum(
                overlap_ms(a, b) > 0 for a, b in itertools.combinations(candidate, 2)
                if a["kind"] != b["kind"]
            ),
        ))

    gate_records = [json.loads(line) for line in gate_trace.read_text().splitlines()] if limit else []
    if limit:
        assert gate_records and all(r["status"] == 0 for r in gate_records)
        assert all(request["submitted_status_rpcs_completed"] == 2 for request in output_rows)
    return dict(mode=limit or "discovery", gate_records=gate_records, t3=version, t3_server_pid=server.pid, git=native(repo, "--version"),
                filesystem=subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", base], text=True).strip(),
                package_binary_sha256=hashlib.file_digest(args.t3.open("rb"), "sha256").hexdigest(),
                fixture_head=head, tracked_files=len(tracked), dirty_source_files=len(dirty.splitlines()),
                positive_trace_overlap_ms=round(positive, 3),
                positive_control_pids=[p["git_pid"] for p in control_pair],
                requests=output_rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "bundle", "scratch", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--node", type=Path, default=shutil.which("node"))
    parser.add_argument("--cap-matrix", action="store_true")
    args = parser.parse_args()
    args.t3 = args.t3.resolve(strict=True)
    args.bundle = args.bundle.resolve(strict=True)
    modes = ("open", "serial", "serial", "open") if args.cap_matrix else (None,)
    results = []
    for mode in modes:
        with tempfile.TemporaryDirectory(prefix="t3-scheduling-", dir=args.scratch) as folder:
            results.append(trial(args, Path(folder), mode))
        result = results if args.cap_matrix else results[0]
        args.output.write_text(json.dumps(result, indent=2) + "\n")
