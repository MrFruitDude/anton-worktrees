"""Compare the RC5, read-ahead and T3-native routes on private APFS images."""
import argparse
from contextlib import contextmanager
import ctypes
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import random
import runpy
import signal
import tempfile
import time

import device_io as io


def cpu(pid):
    values = (ctypes.c_uint64 * 20)()  # Darwin rusage_info_v2
    if LIBPROC.proc_pid_rusage(pid, 2, ctypes.byref(values)):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return dict(server_user_ns=values[2], server_system_ns=values[3],
                child_user_ns=values[12], child_system_ns=values[13])


def counter_control(mount, sample):
    path = mount / "counter-control"
    payload = random.Random(28).randbytes(1024 * 1024)
    with path.open("wb") as stream:
        fcntl.fcntl(stream, 48, 1)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    io.flush(mount, False)
    before = sample()
    with path.open("rb") as stream:
        fcntl.fcntl(stream, 48, 1)
        assert stream.read() == payload
    read = io.delta(before, sample())
    path.unlink()
    assert read["read_bytes"] >= len(payload), read
    return read


def trace_summary(file, windows):
    starts, folders, counters, rows = {}, {}, {}, []
    for line in file.read_text().splitlines():
        event = json.loads(line)
        sid, kind = event["sid"], event["event"]
        if kind == "start" and "update-index" in event["argv"] and "--force-write-index" in event["argv"]:
            starts[sid] = event
        if kind == "def_repo":
            folders[sid] = Path(event["worktree"]).resolve()
        if kind == "data" and event.get("key", "").startswith("refresh/sum_"):
            counters.setdefault(sid, {})[event["key"]] = int(event["value"])
        if kind == "exit" and sid in starts:
            begin = datetime.fromisoformat(starts[sid]["time"]).timestamp() * 1e9
            end = datetime.fromisoformat(event["time"]).timestamp() * 1e9
            for index, (a, b, worktree) in enumerate(windows):
                if folders.get(sid) == worktree:
                    rows.append(dict(index=index, within_rpc=(a <= begin <= end <= b),
                                     duration_ms=1000 * event["t_abs"], exit=event["code"],
                                     counters=counters.get(sid, {})))
    assert all(any(r["index"] == i and r["within_rpc"] for r in rows)
               for i in range(len(windows))), rows
    return rows


def trial(args, namespace, base, arm, traced):
    bench = namespace["bench"]
    output, service = bench.output, bench.service
    route = "builtin" if arm == "builtin" else "anton"
    args.rust = args.candidate if arm == "advice" else args.anton
    with io.apfs(base, owners=True) as (mount, _, sample):
        os.chown(mount, -1, os.getegid())
        (mount / ".metadata_never_index").touch()
        control = counter_control(mount, sample)
        root = mount / "trial"
        root.mkdir()
        trace_file = base / "trace2.jsonl"
        windows, costs, advice = [], [], []
        process = None

        @contextmanager
        def measured_service(command, log, repo, env):
            nonlocal process
            if traced:
                (Path(env["HOME"]) / ".gitconfig").write_text(
                    f"[trace2]\n\teventTarget = {json.dumps(str(trace_file))}\n"
                )
            if arm == "advice":
                env = dict(env, STRATA_EXPERIMENT_APFS_ADVICE="1")
            try:
                with service(command, log, repo, env) as process:
                    yield process
            finally:
                if process is not None:
                    try:
                        os.killpg(process.pid, 0)
                    except ProcessLookupError:
                        pass
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                        raise RuntimeError("profile left processes after termination")

        def measured_output(*command, **kwargs):
            request = kwargs.get("input", "")
            if not request or '"vcs.createWorktree"' not in request:
                return output(*command, **kwargs)
            before = sample()
            before_cpu = cpu(process.pid)
            started = time.perf_counter_ns()
            start = time.time_ns()
            response = output(*command, **kwargs)
            end = time.time_ns()
            elapsed = (time.perf_counter_ns() - started) / 1e6
            after_cpu = cpu(process.pid)
            after = sample()
            folder = Path(json.loads(response)["value"]["worktree"]["path"]).resolve()
            windows.append((start, end, folder))
            costs.append(dict(ms=elapsed, device_io=io.delta(before, after),
                              cpu={key: after_cpu[key] - value for key, value in before_cpu.items()}))
            return response

        bench.output, bench.service = measured_output, measured_service
        try:
            row = bench.trial(args, root, route, None)
        finally:
            bench.output, bench.service = output, service
        namespace["validate"](row, route, row["head"])
        row["edit_control"] = namespace["check_edit"]("/opt/homebrew/bin/git", root, args.path)
        if arm == "advice":
            for line in (root / "trace").read_text().splitlines():
                if line.startswith("readahead "):
                    files, requested, dispatch = map(int, line.split()[1:])
                    advice.append(dict(files=files, accepted_hint_bytes=requested,
                                       stamp_and_dispatch_ms=dispatch / 1e6))
            assert len(advice) == 3, advice
        for request, cost in zip(row["creates"], costs, strict=True):
            request.update(cost)
        if traced:
            row["trace2"] = trace_summary(trace_file, windows)
        row.update(arm=arm, advice=advice, counter_control=control, traced=traced, profile="fresh private APFS")
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("runner", "scratch", "fixture", "anton", "candidate", "t3", "t3-archive", "output"):
        p.add_argument("--" + key, required=True, type=Path)
    p.add_argument("--fixture-bundle", type=Path)
    p.add_argument("--node", default="/opt/homebrew/bin/node")
    p.add_argument("--path", default="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    args = p.parse_args()
    ns = runpy.run_path(str(args.runner))
    bench = ns["bench"]
    args.fixture_repo = args.fixture
    args.mixed, args.skip_browser, args.sample_mtime, args.repeats = False, True, False, 4
    digests = {key: bench.sha(getattr(args, key)) for key in (*ns["SHA256"], "candidate")}
    for key in ("t3", "t3_archive"):
        assert digests[key] == ns["SHA256"][key], digests
    if args.fixture_bundle is not None:
        digests["fixture_bundle"] = bench.sha(args.fixture_bundle)
        assert digests["fixture_bundle"] == ns["FIXTURE_BUNDLE"], digests
    assert digests["candidate"] != digests["anton"]
    orders = (("anton", "advice", "builtin"), ("builtin", "advice", "anton"), ("anton", "advice"))
    result = dict(status="RUNNING", t3_commit=ns["T3_COMMIT"], anton_commit=ns["ANTON_COMMIT"],
                  sha256=digests, orders=orders, trials=[],
                  model=bench.output("/usr/sbin/sysctl", "-n", "hw.model"),
                  macOS=bench.output("/usr/bin/sw_vers", "-productVersion"),
                  git=bench.output("/opt/homebrew/bin/git", "--version"),
                  node=bench.output(args.node, "--version"))

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    for block, order in enumerate(orders):
        for arm in order:
            print("start", block, arm, flush=True)
            with tempfile.TemporaryDirectory(dir=args.scratch, prefix=f"advice-{block}-{arm}-") as folder:
                row = trial(args, ns, Path(folder).resolve(), arm, block == 2)
            row["block"] = block
            result["trials"].append(row)
            save()
            print("done", block, arm, [(r["ms"], r["device_io"]["read_bytes"]) for r in row["creates"]], flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    LIBPROC = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    main()
