#!/usr/bin/env python3
"""Probe actual Git fsmonitor state on a disposable macOS APFS checkout."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import struct
import subprocess
import tempfile
import time

GIT = "/opt/homebrew/bin/git"
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FILES = 6001
NS = 10**9
PATHS = (
    "apps/desktop/src/app/CodexAuthCallback.test.ts",
    "apps/desktop/src/preview/DesktopBrowserHost.test.ts",
)
STATUS = ("status", "--porcelain=v1", "-z", "--untracked-files=no")
CLEAN = b""
DIRTY = {b" M " + os.fsencode(p) for p in PATHS}


def git(repo, *args, trace=False, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    if trace:
        env["GIT_TRACE_FSMONITOR"] = "1"
    start = time.perf_counter_ns()
    cp = subprocess.run([GIT, *args], cwd=repo, env=env, capture_output=True, timeout=60)
    ms = round((time.perf_counter_ns() - start) / 1e6, 3)
    if check and cp.returncode:
        raise RuntimeError(f"{args}: {cp.returncode}: {cp.stderr.decode(errors='replace')}")
    return cp, ms


def status(repo, writable=False, trace=False):
    args = STATUS if writable else ("--no-optional-locks", *STATUS)
    cp, ms = git(repo, *args, trace=trace)
    return cp.stdout, ms, cp.stderr.decode(errors="replace")


def u32(buf, i):
    return struct.unpack_from(">I", buf, i)[0]


def dirty_entries(data):
    """Decode Git EWAH run and literal words into dirty entry positions."""
    bits, length = struct.unpack_from(">II", data)
    assert len(data) == 12 + length * 8
    words = struct.unpack_from(f">{length}Q", data, 8)
    offset = cursor = 0
    dirty = set()
    while offset < length:
        rlw = words[offset]
        offset += 1
        runs = (rlw >> 1) & 0xFFFFFFFF
        literals = rlw >> 33
        if rlw & 1:
            dirty.update(range(cursor, min(bits, cursor + runs * 64)))
        cursor += runs * 64
        for word in words[offset:offset + literals]:
            while word:
                lowest = word & -word
                dirty.add(cursor + lowest.bit_length() - 1)
                word ^= lowest
            cursor += 64
        offset += literals
    assert not dirty or max(dirty) < bits
    return dirty


def inspect(index):
    data = index.read_bytes()
    assert struct.unpack(">4sII", data[:12]) == (b"DIRC", 2, FILES)
    assert hashlib.sha1(data[:-20]).digest() == data[-20:]
    targets = {}
    offset = 12
    for entry in range(FILES):
        ctime_s, ctime_ns, mtime_s, mtime_ns = struct.unpack_from(">IIII", data, offset)
        flags = struct.unpack_from(">H", data, offset + 60)[0]
        assert not flags & 0xF000
        start = offset + 62
        end = data.index(b"\x00", start)
        path = os.fsdecode(data[start:end])
        if path in PATHS:
            targets[path] = {
                "entry": entry, "ctime_ns": ctime_s * NS + ctime_ns,
                "mtime_ns": mtime_s * NS + mtime_ns, "size": u32(data, offset + 36),
            }
        offset += (end - offset + 8) & ~7
    assert set(targets) == set(PATHS)
    found = None
    while offset < len(data) - 20:
        tag = data[offset:offset + 4]
        size = u32(data, offset + 4)
        offset += 8
        if tag == b"FSMN":
            ext = data[offset:offset + size]
            assert u32(ext, 0) == 2
            end = ext.index(b"\x00", 4)
            token = ext[4:end]
            assert end + 5 + u32(ext, end + 1) == len(ext)
            dirty = dirty_entries(ext[end + 5:])
            found = {
                "version": 2, "daemon_token": token.startswith(b"builtin:"),
                "valid_entries": FILES - len(dirty), "dirty_entries": len(dirty),
            }
            for entry in targets.values():
                entry["monitor_valid"] = entry["entry"] not in dirty
        offset += size
    assert offset == len(data) - 20
    return {"index_mtime_ns": index.stat().st_mtime_ns, "FSMN": found, "targets": targets}


def backdate(index):
    os.utime(index, ns=(NS, NS))
    assert index.stat().st_mtime_ns == NS


def clean_timing(repo, index, arm):
    before = inspect(index)
    first, first_ms, _ = status(repo)
    assert first == CLEAN
    warm = []
    for _ in range(3):
        out, ms, _ = status(repo)
        assert out == CLEAN
        warm.append(ms)
    assert index.stat().st_mtime_ns == before["index_mtime_ns"]
    return {"arm": arm, "before": before, "first_ms": first_ms, "warm_ms": warm}


def checked_edit(repo, index, originals, arm, monitor):
    start_offset = 0.03
    time.sleep((start_offset - (time.time() % 1)) % 1)
    second = time.time_ns() // NS
    stamp = second * NS + 1_000_000
    for name in PATHS:
        path = repo / name
        os.utime(path, ns=(stamp, stamp))
    git(repo, "add", "--", *PATHS)
    assert git(repo, "diff", "--cached", "--name-only")[0].stdout == b""
    prime_ms = None
    if monitor:
        out, prime_ms, _ = status(repo, writable=True)
        assert out == CLEAN
    if arm != "monitor_normal_mtime":
        backdate(index)
    evidence = inspect(index)
    before = {name: (repo / name).stat() for name in PATHS}
    assert all(evidence["targets"][name]["mtime_ns"] == before[name].st_mtime_ns for name in PATHS)
    after = {}
    for name in PATHS:
        path = repo / name
        with path.open("r+b") as f:
            f.write(bytes([originals[name][0] ^ 1]))
        original = before[name]
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        modified = path.stat()
        assert modified.st_size == original.st_size and modified.st_mtime_ns == original.st_mtime_ns
        assert modified.st_ctime_ns != original.st_ctime_ns
        assert modified.st_ctime_ns // NS == modified.st_mtime_ns // NS == second
        after[name] = modified.st_ctime_ns
    out, ms, trace = status(repo, trace=monitor)
    assert index.stat().st_mtime_ns == evidence["index_mtime_ns"]
    seen = set(out.split(b"\0")[:-1])
    assert seen <= DIRTY
    alt = repo / ".git" / "fixture-oracle.index"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_INDEX_FILE=str(alt), LC_ALL="C")
    oracle_args = [GIT, "-c", "core.fsmonitor=false"]
    for args in [("read-tree", "HEAD"), STATUS]:
        oracle = subprocess.run([*oracle_args, *args], cwd=repo, env=env, check=True, capture_output=True, timeout=60)
    assert set(oracle.stdout.split(b"\0")[:-1]) == DIRTY
    alt.unlink()
    for name in PATHS:
        (repo / name).write_bytes(originals[name])
    assert status(repo, writable=True)[0] == CLEAN
    return {
        "arm": arm, "before_edit": evidence, "prime_ms": prime_ms,
        "changed_ctime_ns": after, "same_second": True, "oracle_detected": len(DIRTY),
        "status_ms_with_trace": ms, "detected": len(seen),
        "fsmonitor_invalidated_targets": sum(f"INV: '{name}'" in trace for name in PATHS),
        "restored_clean": True,
    }


def profile(root, source, relaxed):
    repo = root / ("relaxed" if relaxed else "default")
    git(root, "clone", "-q", "--no-checkout", "--shared", source, repo)
    for key, value in {
        "index.version": "2", "index.skipHash": "false", "core.fsmonitor": "false",
        "core.untrackedCache": "false", "core.splitIndex": "false", "index.threads": "1",
        "core.trustctime": "false" if relaxed else "true",
        "core.checkstat": "minimal" if relaxed else "default",
    }.items():
        git(repo, "config", key, value)
    git(repo, "reset", "--hard", "HEAD")
    assert git(repo, "rev-parse", "HEAD^{tree}")[0].stdout.decode().strip() == TREE
    originals = {name: (repo / name).read_bytes() for name in PATHS}
    index = repo / ".git" / "index"
    assert inspect(index)["FSMN"] is None
    backdate(index)
    row = {"relaxed": relaxed, "clean": [clean_timing(repo, index, "disabled")], "edits": []}
    for _ in range(3):
        row["edits"].append(checked_edit(repo, index, originals, "disabled", False))
    git(repo, "config", "core.fsmonitor", "true")
    try:
        _, row["daemon_start_ms"] = git(repo, "fsmonitor--daemon", "start")
        running, _ = git(repo, "fsmonitor--daemon", "status")
        row["daemon_running_confirmed"] = "watching" in (running.stdout + running.stderr).decode().lower()
        assert row["daemon_running_confirmed"]
        backdate(index)
        row["clean"].append(clean_timing(repo, index, "monitor_unprimed"))
        assert row["clean"][-1]["before"]["FSMN"] is None
        out, row["first_writable_prime_ms"], _ = status(repo, writable=True)
        assert out == CLEAN
        # A writable first status may only add FSMN. Continue until it saves valid bits.
        row["extra_prime_ms"] = []
        for _ in range(3):
            fsm = inspect(index)["FSMN"]
            if fsm and fsm["valid_entries"] == FILES:
                break
            out, ms, _ = status(repo, writable=True)
            assert out == CLEAN
            row["extra_prime_ms"].append(ms)
        backdate(index)
        row["clean"].append(clean_timing(repo, index, "monitor_primed"))
        for arm in ("monitor_primed", "monitor_normal_mtime"):
            for _ in range(3):
                row["edits"].append(checked_edit(repo, index, originals, arm, True))
    finally:
        git(repo, "fsmonitor--daemon", "stop", check=False)
        stopped, _ = git(repo, "fsmonitor--daemon", "status", check=False)
        row["daemon_stopped_confirmed"] = stopped.returncode != 0
        assert row["daemon_stopped_confirmed"]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    a = parser.parse_args()
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard == resource.RLIM_INFINITY or hard >= 1024:
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1024), hard))
    with tempfile.TemporaryDirectory(prefix="anton-fsm-", dir="/private/tmp") as temp:
        root = Path(temp)
        device = subprocess.check_output(["/bin/df", "-P", root], text=True).splitlines()[-1].split()[0]
        fs = subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
        assert "APFS" in fs
        result = {
            "git": git(root, "--version")[0].stdout.decode().strip(),
            "macos": subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
            "filesystem": "APFS", "nofile_soft": resource.getrlimit(resource.RLIMIT_NOFILE)[0],
            "fixture_tree": TREE, "entries": FILES,
            "profiles": [profile(root, a.fixture.resolve(), relaxed) for relaxed in (False, True)],
        }
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
