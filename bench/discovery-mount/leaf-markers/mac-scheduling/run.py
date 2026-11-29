"""Trace status work around packaged T3's foreground Anton checkout refresh."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import json
from pathlib import Path
import runpy
import tempfile
import time


def scan(file, window, worktree):
    records = {}
    for line in file.read_text().splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        row = records.setdefault(event["sid"], {})
        kind = event["event"]
        if kind == "start":
            argv = event["argv"]
            verbs = ("status", "diff", "diff-index", "diff-files", "update-index", "check-ignore",
                     "check-attr", "worktree", "rev-parse", "ls-files", "branch", "symbolic-ref")
            row["verb"] = next((verb for verb in verbs if verb in argv[1:]), "other")
            row["force_refresh"] = row["verb"] == "update-index" and "--force-write-index" in argv
            row["start"] = round(datetime.fromisoformat(event["time"]).timestamp() * 1e9)
        elif kind == "def_repo":
            row["path"] = Path(event["worktree"])
        elif kind == "data" and event.get("key", "").startswith("refresh/sum_"):
            row.setdefault("counters", {})[event["key"]] = int(event["value"])
        elif kind == "exit":
            row["end"] = round(datetime.fromisoformat(event["time"]).timestamp() * 1e9)
            row["code"] = event["code"]
    return {sid: row for sid, row in records.items()
            if row.get("path") == worktree and row.get("start", 0) >= window}


def trace_events(stream):
    while line := stream.readline():
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            stream.seek(stream.tell() - len(line))
            return


def foreground(file, offset, parent, existing, create):
    deadline = time.monotonic() + 4
    starts, candidates = set(), {}
    with file.open() as stream:
        stream.seek(offset)
        while not create.done() and time.monotonic() < deadline:
            for event in trace_events(stream):
                sid, kind = event["sid"], event["event"]
                if kind == "start" and {"update-index", "--force-write-index"}.issubset(event["argv"]):
                    starts.add(sid)
                elif kind == "def_repo" and sid in starts:
                    worktree = Path(event["worktree"])
                    if worktree.parent == parent and worktree not in existing:
                        candidates[sid] = worktree
                elif kind == "exit":
                    candidates.pop(sid, None)
            if candidates:
                return next(iter(candidates.items()))
            time.sleep(.01)
    return None


def gate(file, offset, refresh):
    deadline = time.monotonic() + 2
    with file.open() as stream:
        stream.seek(offset)
        while time.monotonic() < deadline:
            if any(event["sid"] == refresh and event["event"] == "exit" for event in trace_events(stream)):
                return "refresh-exited"
            time.sleep(.01)
    return "deadline"


def summarise(file, runs, first_status):
    for row in runs:
        events = scan(file, row.pop("start_ns"), row.pop("worktree"))
        start_ns = row.pop("origin_ns")
        foreground_events = [event for event in events.values()
                             if event["force_refresh"] and "end" in event and
                             (event["end"] - start_ns) / 1e6 <= row["create_rpc_ms"]]
        assert len(foreground_events) == 1, foreground_events
        refresh = foreground_events[0]
        row["foreground_ms"] = (refresh["end"] - refresh["start"]) / 1e6
        row["foreground_counters"] = refresh.get("counters", {})
        row["git"] = []
        for event in events.values():
            if "end" not in event:
                continue
            overlap = event is not refresh and event["start"] < refresh["end"] and event["end"] > refresh["start"]
            enter = (event["start"] - start_ns) / 1e6
            leave = (event["end"] - start_ns) / 1e6
            row["git"].append(dict(verb=event["verb"], force_refresh=event["force_refresh"],
                                  overlaps_foreground=overlap, start_ms=enter, end_ms=leave,
                                  code=event["code"]))
        row["git"].sort(key=lambda event: event["start_ms"])
        row["first_external_status_ms"] = first_status[row["index"]]
    return runs


def profile(args, ns, root, mode):
    bench = ns["bench"]
    output, service = bench.output, bench.service
    trace = root / "trace.jsonl"
    runs = []

    @contextmanager
    def traced_service(command, log, repo, env):
        (Path(env["HOME"]) / ".gitconfig").write_text(
            f"[trace2]\n\teventTarget = {json.dumps(str(trace))}\n"
        )
        with service(command, log, repo, env) as process:
            yield process

    def intercept(*command, **kwargs):
        raw = kwargs.get("input", "")
        if not raw or '"vcs.createWorktree"' not in raw:
            result = output(*command, **kwargs)
            if (runs and len(command) > 3 and command[1] == "-C" and command[3] == "status"
                    and Path(command[2]) == runs[-1]["worktree"]):
                runs[-1]["through_first_external_status_ms"] = (time.time_ns() - runs[-1]["origin_ns"]) / 1e6
            return result
        request = json.loads(raw)
        index = len(runs)
        parent = (root / "profile/worktrees/fixture").resolve()
        row = dict(index=index, status_mode=(mode if index else "cold"))
        start = time.time_ns()
        row.update(start_ns=start, origin_ns=start)
        if index == 0 or mode == "default":
            response = output(*command, **kwargs)
            returned = time.time_ns()
            status_returned = returned
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                def create_rpc():
                    result = output(*command, **kwargs)
                    return result, time.time_ns()

                offset = trace.stat().st_size
                create = pool.submit(create_rpc)
                ongoing = foreground(trace, offset, parent, {item["worktree"] for item in runs}, create)
                row["observed_refresh"] = ongoing is not None
                gate_start = time.time_ns()
                if ongoing is None:
                    completed, _ = create.result()
                    worktree = Path(json.loads(completed)["value"]["worktree"]["path"]).resolve()
                    if mode in ("gated", "native-gated"):
                        row["gate"] = "no-refresh-observed"
                else:
                    refresh, worktree = ongoing
                    if mode in ("gated", "native-gated"):
                        row["gate"] = gate(trace, offset, refresh)
                status_sent = time.time_ns()
                row["wait_ms"] = (status_sent - gate_start) / 1e6
                row["status_send_ms"] = (status_sent - start) / 1e6
                if mode in ("native", "native-gated"):
                    status = output(args.git, "-C", worktree, "status", "--porcelain=v1", env=kwargs["env"])
                    assert status == ""
                    row["status_success"] = True
                else:
                    status_request = dict(request, tag="vcs.refreshStatus", payload=dict(cwd=str(worktree), localOnly=True))
                    status = json.loads(output(*command, **dict(kwargs, input=json.dumps(status_request))))
                    row["status_success"] = status["_tag"] == "Success"
                    if row["status_success"]:
                        value = status["value"]
                        row["status"] = dict(is_repo=value["isRepo"],
                                             working_tree_changed=value["hasWorkingTreeChanges"],
                                             changed_files=len(value["workingTree"]["files"]),
                                             expected_branch=value["refName"] == request["payload"]["newRefName"])
                    else:
                        error = status.get("cause", [{}])[0].get("error", {})
                        row["status_failure"] = dict(kind=error.get("_tag"), operation=error.get("operation"),
                                                     index_locked="index is locked" in error.get("detail", ""))
                status_returned = time.time_ns()
                response, returned = create.result()
            row["status_return_ms"] = (status_returned - start) / 1e6
        row["create_rpc_ms"] = (returned - start) / 1e6
        row["joint_completion_ms"] = (max(returned, status_returned) - start) / 1e6
        value = json.loads(response)["value"]["worktree"]
        row["worktree"] = Path(value["path"]).resolve()
        if index and mode != "default":
            assert row["worktree"] == worktree
        runs.append(row)
        return response

    bench.output, bench.service = intercept, traced_service
    try:
        row = bench.trial(args, root, "anton", None)
    finally:
        bench.output, bench.service = output, service
    ns["validate"](row, "anton", row["head"])
    requests = summarise(trace, runs, [r["first_status_ms"] for r in row["creates"]])
    for request, checkout in zip(requests, row["creates"], strict=True):
        request["seed_hits"] = checkout["seed_hits"]
        assert request["foreground_counters"]["refresh/sum_scan"] == (6001 if request["index"] else 0)
    return requests


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("runner", "scratch", "fixture", "anton", "t3", "t3-archive", "output"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--node", default="/opt/homebrew/bin/node")
    p.add_argument("--git", default="/opt/homebrew/bin/git")
    p.add_argument("--path", default="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    p.add_argument("--only", nargs="+", choices=("default", "native", "native-gated", "overlap", "gated"))
    args = p.parse_args()
    ns = runpy.run_path(str(args.runner))
    bench = ns["bench"]
    assert bench.MAC
    args.rust, args.fixture_repo = args.anton, args.fixture
    args.mixed, args.skip_browser, args.sample_mtime, args.repeats = False, True, False, 4
    sums = {key: bench.sha(getattr(args, key)) for key in ns["SHA256"]}
    assert all(sums[key] == ns["SHA256"][key] for key in ("t3", "t3_archive"))
    assert bench.output(args.anton, "--version") == "strata-worktrees 0.2.0-rc.5"
    orders = args.only or ("default", "native", "native-gated", "native-gated", "native", "overlap", "gated", "gated", "overlap")
    result = dict(status="RUNNING", orders=orders, trials=[], sha256=sums, t3=bench.output(args.t3, "--version"),
                  model=bench.output("/usr/sbin/sysctl", "-n", "hw.model"),
                  macos=bench.output("/usr/bin/sw_vers", "-productVersion"),
                  git=bench.output(args.git, "--version"), fixture_tree=ns["FIXTURE_TREE"])

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    for position, mode in enumerate(orders):
        print("start", mode, flush=True)
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"sched-{mode}-") as folder:
            requests = profile(args, ns, Path(folder).resolve(), mode)
        result["trials"].append(dict(position=position, mode=mode, requests=requests))
        save()
        print(mode, [(round(r["joint_completion_ms"]), sum(e["overlaps_foreground"] for e in r["git"]))
                     for r in requests], flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
