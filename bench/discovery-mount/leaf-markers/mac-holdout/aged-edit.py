#!/usr/bin/env python3
"""Probe a restored-mtime edit before first status on separately configured, aged-cache checkouts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import struct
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
parser.add_argument("--fixture", type=Path)
parser.add_argument("--anton", type=Path)
args = parser.parse_args()
args.t3 = args.t3.resolve(strict=True)
args.scratch = args.scratch.resolve(strict=True)
args.fixture_repo = args.fixture.resolve(strict=True) if args.fixture else None
args.rust = args.anton.resolve(strict=True) if args.anton else None
args.mixed, args.skip_browser, args.sample_mtime, args.repeats = False, True, False, 4
seconds = 10**9
responses = []
edits = []
options = (None, "core.trustctime=false", "core.checkStat=minimal")
cold_observed = None
rel = "apps/server/src/assets/AssetAccess.test.ts" if args.fixture else "d0/f0"
expected_files = namespace["FILES"] if args.fixture else 128


def entry_times(index, file):
    data = index.read_bytes()
    magic, version, count = struct.unpack_from(">4sII", data)
    assert magic == b"DIRC" and version in (2, 3)
    offset = 12
    for _ in range(count):
        cs, cn, ms, mn = struct.unpack_from(">4I", data, offset)
        flags = struct.unpack_from(">H", data, offset + 60)[0]
        name_start = offset + (64 if flags & 0x4000 else 62)
        name_end = data.index(b"\0", name_start)
        if data[name_start:name_end] == file.encode():
            return cs * seconds + cn, ms * seconds + mn
        offset += (name_end + 1 - offset + 7) // 8 * 8
    raise AssertionError(f"missing index entry for {file}")


def intercept(*command, **kwargs):
    global cold_observed
    request = kwargs.get("input", "")
    if request and '"vcs.createWorktree"' in request:
        cached_files = []
        if responses:
            if arm == "anton":
                cache = Path(kwargs["env"]["STRATA_HOME"]) / "seeds"
                cached_files = list(cache.rglob(f"tree/{rel}"))
            else:
                cache = Path(kwargs["env"]["T3CODE_HOME"]) / "caches/worktree-checkouts"
                cached_files = list(cache.glob(f"*/*/files/{rel}"))
            assert len(cached_files) == int(arm != "stock")
        if len(responses) == 1:
            cold_observed = time.time_ns()
            time.sleep(2.5)
        started = time.time_ns()
        result = output(*command, **kwargs)
        returned = time.time_ns()
        path = Path(json.loads(result)["value"]["worktree"]["path"])
        responses.append((path, started, returned, cached_files))
        return result
    if len(responses) >= 2 and len(edits) < len(responses) - 1 and command[1:2] == ("-C",):
        checkout, rpc_started, returned, cached_files = responses[-1]
        if command[2:4] == (checkout, "status"):
            setting = options[len(responses) - 2]
            status_command = [command[0], "--no-optional-locks"]
            if setting:
                status_command.extend(("-c", setting))
            status_command.extend(command[1:])
            file = checkout / rel
            index = Path((checkout / ".git").read_text().strip().split("gitdir: ", 1)[1]) / "index"
            shared = any(bench.apfs_stream(candidate)[0] == bench.apfs_stream(file)[0]
                         for candidate in cached_files)
            original = file.read_bytes()
            times = file.stat()
            index_times = index.stat()
            entry_ctime, entry_mtime = entry_times(index, rel)
            donor_age = (rpc_started - cached_files[0].stat().st_mtime_ns) / 1e6 if cached_files else None
            changed = bytes([original[0] ^ 1]) + original[1:]
            started = time.time_ns()
            file.write_bytes(changed)
            os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
            observed = file.stat()
            exact = observed.st_size == times.st_size and observed.st_mtime_ns == times.st_mtime_ns
            assert file.read_bytes() == changed
            try:
                first_status = output(*status_command, **kwargs)
            finally:
                file.write_bytes(original)
                os.utime(file, ns=(times.st_atime_ns, times.st_mtime_ns))
            restored = file.read_bytes()
            assert restored == original and file.stat().st_mtime_ns == times.st_mtime_ns
            assert first_status in ("", f"M {rel}")
            edits.append({
                "branch": f"bench-{len(responses) - 1}",
                "git_configuration": setting or "default",
                "root_relative_path": rel,
                "edit_file_shared_cache_before_write": shared,
                "same_size_and_mtime": exact,
                "status_stdout": first_status,
                "status_detected": first_status == f"M {rel}",
                "size_bytes": len(original),
                "original_sha256": hashlib.sha256(original).hexdigest(),
                "edited_sha256": hashlib.sha256(changed).hexdigest(),
                "restored_sha256": hashlib.sha256(restored).hexdigest(),
                "rpc_return_second": returned // seconds,
                "edit_second": started // seconds,
                "original_file_mtime_second": times.st_mtime_ns // seconds,
                "original_file_ctime_second": times.st_ctime_ns // seconds,
                "edited_file_ctime_second": observed.st_ctime_ns // seconds,
                "index_mtime_second": index_times.st_mtime_ns // seconds,
                "index_ctime_second": index_times.st_ctime_ns // seconds,
                "index_entry_mtime_second": entry_mtime // seconds,
                "index_entry_ctime_second": entry_ctime // seconds,
                "warm_rpc_started_ms_since_cache_or_control_observed": (rpc_started - cold_observed) / 1e6,
                "donor_file_mtime_age_ms_at_rpc_start": donor_age,
                "edit_ms_after_rpc_return": (started - returned) / 1e6,
                "file_mtime_age_ms": (started - times.st_mtime_ns) / 1e6,
                "file_ctime_age_ms": (started - times.st_ctime_ns) / 1e6,
                "index_mtime_age_ms": (started - index_times.st_mtime_ns) / 1e6,
                "index_ctime_age_ms": (started - index_times.st_ctime_ns) / 1e6,
                "index_entry_mtime_age_ms": (started - entry_mtime) / 1e6,
                "index_entry_ctime_age_ms": (started - entry_ctime) / 1e6,
                "file_ctime_advance_ms": (observed.st_ctime_ns - times.st_ctime_ns) / 1e6,
                "same_second_as_rpc_return": started // seconds == returned // seconds,
                "same_second_as_file_mtime": started // seconds == times.st_mtime_ns // seconds,
                "same_second_as_index_mtime": started // seconds == index_times.st_mtime_ns // seconds,
            })
    return output(*command, **kwargs)


bench.output = intercept
report = {
    "t3": output(args.t3, "--version"),
    "t3_binary_sha256": bench.sha(args.t3),
    "macos": output("/usr/bin/sw_vers", "-productVersion"),
    "machine": output("/usr/sbin/sysctl", "-n", "hw.model"),
    "git": output("/opt/homebrew/bin/git", "--version"),
    "filesystem": "APFS",
    "fixture_regular_files": expected_files,
    "status_uses_optional_locks": False,
    "trials": [],
}
assert report["t3"] == "t3 v0.1.14-nightly.20261129.5452"
assert report["t3_binary_sha256"] == namespace["SHA256"]["t3"]
device = output("/bin/df", "-P", args.scratch).splitlines()[-1].split()[0]
assert "APFS" in output("/usr/sbin/diskutil", "info", device)
if args.rust:
    report.update(anton=output(args.rust, "--version"), anton_binary_sha256=bench.sha(args.rust))
    assert report["anton"] == "strata-worktrees 0.2.0-rc.5"
arms = ("stock", "builtin", "anton") if args.rust else ("stock", "builtin")
for arm in arms:
    edits.clear()
    responses.clear()
    with tempfile.TemporaryDirectory(prefix=f"aged-{arm}-", dir=args.scratch, ignore_cleanup_errors=True) as folder:
        row = bench.trial(args, Path(folder), arm, None)
        for index, edit in enumerate(edits, 1):
            request = row["creates"][index]
            edit["shared_cache_files_after_edit_and_restore"] = request["storage"]["cache_payload_shared_by_checkout"][index]
            edit["anton_seed_hits"] = request["seed_hits"]
            edit["checkout_status_after_restore"] = request["status"]
            edit["checkout_manifest_after_restore"] = request["checksum"]
        report["trials"].append({
            "arm": arm, "head": row["head"], "fixture_tree": row["fixture_tree"],
            "fixture_manifest": row["fixture_sha256"], "probes": list(edits),
        })
        args.output.write_text(json.dumps(report, indent=2) + "\n")
        assert len(edits) == 3 and row["regular_files"] == expected_files
        if args.fixture:
            assert row["fixture_tree"] == namespace["FIXTURE_TREE"]
            assert row["fixture_sha256"] == namespace["FIXTURE_MANIFEST"]
        for edit in edits:
            assert edit["same_size_and_mtime"] and edit["same_second_as_rpc_return"]
            assert edit["warm_rpc_started_ms_since_cache_or_control_observed"] > 2000
            assert edit["edit_ms_after_rpc_return"] < 50
            assert edit["edit_file_shared_cache_before_write"] == (arm != "stock")
            assert edit["anton_seed_hits"] == int(arm == "anton")
            if arm != "stock":
                assert edit["donor_file_mtime_age_ms_at_rpc_start"] > 2000
                assert edit["shared_cache_files_after_edit_and_restore"] == expected_files - 1
            else:
                assert edit["shared_cache_files_after_edit_and_restore"] == 0
