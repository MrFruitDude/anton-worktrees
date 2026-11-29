#!/usr/bin/env python3
"""Probe a restored-mtime edit before the first external status on a small fixture."""
import argparse
import json
import os
from pathlib import Path
import runpy
import tempfile
import time

namespace = runpy.run_path(str(Path(__file__).with_name("run.py")))
bench = namespace["bench"]
output = bench.output
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--t3", type=Path, required=True)
parser.add_argument("--scratch", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--node", required=True)
parser.add_argument("--path", required=True)
args = parser.parse_args()
args.t3 = args.t3.resolve(strict=True)
args.scratch = args.scratch.resolve(strict=True)
args.fixture_repo = None
args.mixed, args.skip_browser, args.sample_mtime, args.repeats = False, True, False, 2
seconds = 10**9
edit = None
responses = []


def intercept(*command, **kwargs):
    global edit
    request = kwargs.get("input", "")
    if request and '"vcs.createWorktree"' in request:
        result = output(*command, **kwargs)
        sampled = time.time_ns()
        responses.append((Path(json.loads(result)["value"]["worktree"]["path"]), sampled))
        return result
    if len(responses) == 2 and edit is None and command[1:2] == ("-C",):
        checkout, returned = responses[-1]
        if command[2:4] == (checkout, "status"):
            file = checkout / "d0/f0"
            index = Path((checkout / ".git").read_text().strip().split("gitdir: ", 1)[1]) / "index"
            cache = Path(kwargs["env"]["T3CODE_HOME"]) / "caches/worktree-checkouts"
            cached_files = list(cache.glob("*/*/files/d0/f0"))
            shared = any(bench.apfs_stream(candidate)[0] == bench.apfs_stream(file)[0]
                         for candidate in cached_files)
            original = file.read_bytes()
            times = file.stat()
            index_time = index.stat().st_mtime_ns
            changed = bytes([original[0] ^ 1]) + original[1:]
            started = time.time_ns()
            file.write_bytes(changed)
            os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
            observed = file.stat()
            exact = observed.st_size == times.st_size and observed.st_mtime_ns == times.st_mtime_ns
            try:
                detected = output(*command, **kwargs) == "M d0/f0"
            finally:
                file.write_bytes(original)
                os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
            edit = {
                "root_relative_path": "d0/f0",
                "edit_file_shared_cache_before_write": shared,
                "same_size_and_mtime": exact,
                "status_detected": detected,
                "edit_ms_after_rpc_return": (started - returned) / 1e6,
                "file_mtime_age_ms": (started - times.st_mtime_ns) / 1e6,
                "same_second_as_rpc_return": started // seconds == returned // seconds,
                "same_second_as_file_mtime": started // seconds == times.st_mtime_ns // seconds,
                "same_second_as_index_mtime": started // seconds == index_time // seconds,
            }
    return output(*command, **kwargs)


bench.output = intercept
result = []
for arm in ("stock", "builtin"):
    edit = None
    responses.clear()
    with tempfile.TemporaryDirectory(prefix=f"early-{arm}-", dir=args.scratch, ignore_cleanup_errors=True) as folder:
        row = bench.trial(args, Path(folder), arm, None)
        assert edit is not None and edit["same_size_and_mtime"]
        hit_files = row["creates"][1]["storage"]["cache_payload_shared_by_checkout"][1]
        result.append({"arm": arm, "regular_files": row["regular_files"], "warm_shared_clone_ids_after_edit_and_restore": hit_files, **edit})
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        assert edit["edit_file_shared_cache_before_write"] == (arm == "builtin")
        assert hit_files in ((127, 128) if arm == "builtin" else (0,))
