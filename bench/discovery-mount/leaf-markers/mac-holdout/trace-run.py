#!/usr/bin/env python3
"""Trace four checkout creates with built-in T3 or Anton caching."""
from datetime import datetime
import json
from pathlib import Path
import runpy
import sys
import time

namespace = runpy.run_path(str(Path(__file__).with_name("run.py")))
bench = namespace["bench"]
trial = bench.trial
service = bench.service
output = bench.output
selected_arm = sys.argv.pop(1)
assert selected_arm in ("builtin", "anton")
trace_file = Path(sys.argv.pop(1)).resolve()
assert not trace_file.exists(), "Trace2 requires a new log path"
summary_file = trace_file.with_suffix(".summary.json")
rpc_windows = []


def trace_service(command, log, repo, env):
    # Anton's shim bypasses acceleration for GIT_TRACE2_EVENT in its environment.
    # Configure Git inside this trial's disposable HOME so the shim stays eligible.
    (Path(env["HOME"]) / ".gitconfig").write_text(f"[trace2]\n\teventTarget = {json.dumps(str(trace_file))}\n")
    return service(command, log, repo, env)


def trace_output(*args, **kwargs):
    request = kwargs.get("input", "")
    if request and '"vcs.createWorktree"' in request:
        start_ns = time.time_ns()
        result = output(*args, **kwargs)
        response = json.loads(result)["value"]
        rpc_windows.append((start_ns, time.time_ns(), response["worktree"]["path"]))
        return result
    return output(*args, **kwargs)


def trace_trial(args, root, arm, capacity):
    assert arm == "stock"
    row = trial(args, root, selected_arm, capacity)
    namespace["validate"](row, selected_arm, row["head"])
    summaries = []
    starts = {}
    labels = {}
    counters = {}
    for line in trace_file.read_text().splitlines():
        event = json.loads(line)
        sid = event["sid"]
        if event["event"] == "start":
            argv = event["argv"]
            verbs = [v for v in ("status", "update-index", "worktree") if v in argv]
            if verbs:
                starts[sid] = (verbs[0], event["time"], argv)
        elif event["event"] == "def_repo":
            labels[sid] = Path(event["worktree"]).resolve()
        elif event["event"] == "data" and event.get("key", "").startswith("refresh/sum_"):
            counters.setdefault(sid, {})[event["key"]] = int(event["value"])
        elif event["event"] == "exit" and sid in starts:
            verb, start, argv = starts[sid]
            is_create = verb == "worktree" and "add" in argv
            is_refresh = verb == "update-index" and "--force-write-index" in argv
            if is_create or is_refresh or verb == "status":
                candidate = next(
                    ((i, start_ns, end_ns) for i, (start_ns, end_ns, folder) in enumerate(rpc_windows)
                     if labels.get(sid) == Path(folder).resolve() or (is_create and folder in argv)),
                    None,
                )
                if candidate is None:
                    continue
                index, rpc_start, rpc_end = candidate
                start_ns = round(datetime.fromisoformat(start).timestamp() * 1_000_000_000)
                exit_ns = round(datetime.fromisoformat(event["time"]).timestamp() * 1_000_000_000)
                summaries.append({
                    "index": index,
                    "command": verb,
                    "is_external_status": verb == "status" and "-C" in argv,
                    "start_ms_from_rpc_start": (start_ns - rpc_start) / 1e6,
                    "exit_ms_from_rpc_return": (exit_ns - rpc_end) / 1e6,
                    "duration_ms": event["t_abs"] * 1000,
                    "exit": event["code"],
                    **({"index_refresh_counters": counters[sid]} if sid in counters else {}),
                })
    for index in range(4):
        assert any(e["index"] == index and e["command"] == "update-index" and e["exit_ms_from_rpc_return"] < 0 for e in summaries)
        assert any(e["index"] == index and e["is_external_status"] for e in summaries)
    row["edit_control"] = namespace["check_edit"]("/opt/homebrew/bin/git", root, args.path)
    row["profile"] = "fresh isolated trace-enabled profile"
    summary_file.write_text(json.dumps({"trial": row, "git_events": summaries}, indent=2) + "\n")
    raise SystemExit(0)


bench.service = trace_service
bench.output = trace_output
bench.trial = trace_trial
namespace["main"]()
