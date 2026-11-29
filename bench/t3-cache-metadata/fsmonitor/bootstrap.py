#!/usr/bin/env python3
"""Test checkout-local bootstrap from a real Git-generated empty FSMN index."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import stat
import struct
import subprocess
import tempfile
import time

from probe import FILES, GIT, NS, PATHS, STATUS, TREE, backdate, dirty_entries, git, inspect

TARGET, OTHER = PATHS


def millis(start):
    return round((time.perf_counter_ns() - start) / 1e6, 3)


def alternate(repo, index, *args, instrument=False, override_monitor=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", LC_ALL="C")
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    if instrument:
        env.update(GIT_TRACE2_EVENT="1", GIT_TRACE_FSMONITOR="1")
    command = [GIT]
    if override_monitor:
        command.extend(("-c", "core.fsmonitor=false"))
    start = time.perf_counter_ns()
    cp = subprocess.run([*command, *args], cwd=repo, env=env, check=True,
                        capture_output=True, timeout=60)
    return cp.stdout, cp.stderr.decode(errors="replace"), millis(start)


def fsmn_from_empty(repo, alternate_index):
    begin = time.perf_counter_ns()
    alternate(repo, alternate_index, "read-tree", "--empty")
    data = alternate_index.read_bytes()
    assert data[:12] == b"DIRC" + struct.pack(">II", 2, 0)
    assert b"FSMN" not in data[12:-20]
    alternate(repo, alternate_index, *STATUS)
    data = alternate_index.read_bytes()
    alternate_index.unlink()
    command_ms = millis(begin)
    assert hashlib.sha1(data[:-20]).digest() == data[-20:]
    i, found = 12, None
    while i < len(data) - 20:
        tag, size = struct.unpack_from(">4sI", data, i)
        if tag == b"FSMN":
            found = data[i:i + 8 + size]
        i += 8 + size
    assert found and i == len(data) - 20
    ext = found[8:]
    assert ext[:4] == struct.pack(">I", 2)
    end = ext.index(b"\x00", 4)
    token = ext[4:end]
    bitmap_size, bits = struct.unpack_from(">II", ext, end + 1)
    assert token.startswith(b"builtin:") and end + 5 + bitmap_size == len(ext)
    assert bits == 0 and dirty_entries(ext[end + 5:]) == set()
    return found, {
        "commands_ms": command_ms, "index_entries": 0, "extension_version": 2,
        "builtin_token": True, "bitmap_bits": bits, "bitmap_serialized_bytes": bitmap_size,
        "token_hash": hashlib.sha256(token).hexdigest(),
    }


def tree_entries(repo):
    data = git(repo, "ls-tree", "-r", "-z", "HEAD")[0].stdout
    entries = []
    for row in data.split(b"\x00")[:-1]:
        info, path = row.split(b"\t", 1)
        mode, kind, oid = info.split()
        assert kind == b"blob" and mode in (b"100644", b"100755")
        entries.append((os.fsdecode(path), mode == b"100755", bytes.fromhex(oid.decode())))
    assert len(entries) == FILES
    return entries


def verify(repo, entries, after_target=None):
    start = time.perf_counter_ns()
    mismatch = []
    size = 0
    for name, executable, oid in entries:
        path = repo / name
        before = path.lstat()
        data = path.read_bytes()
        after = path.lstat()
        size += len(data)
        current = hashlib.sha1(f"blob {len(data)}\x00".encode() + data).digest()
        if (not stat.S_ISREG(before.st_mode)
                or bool(before.st_mode & stat.S_IXUSR) != executable
                or (before.st_dev, before.st_ino, before.st_mode, before.st_size,
                    before.st_mtime_ns, before.st_ctime_ns) !=
                   (after.st_dev, after.st_ino, after.st_mode, after.st_size,
                    after.st_mtime_ns, after.st_ctime_ns)
                or current != oid):
            mismatch.append(name)
        if name == TARGET and after_target is not None:
            after_target()
    return mismatch, {"files": len(entries), "bytes": size, "ms": millis(start)}


def edit(path, original_byte, mode=False, same_second=True):
    before = path.stat()
    if mode:
        path.chmod(stat.S_IMODE(before.st_mode) ^ stat.S_IXUSR)
    else:
        with path.open("r+b") as f:
            f.write(bytes([original_byte ^ 1]))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns)
    assert before.st_ctime_ns != after.st_ctime_ns
    if same_second:
        assert after.st_ctime_ns // NS == before.st_mtime_ns // NS, (before, after)
    return {"same_second": after.st_ctime_ns // NS == before.st_mtime_ns // NS,
            "same_size": True, "restored_mtime": not mode, "mode_changed": mode}


def install(index, native, extension):
    start = time.perf_counter_ns()
    assert struct.unpack(">4sII", native[:12]) == (b"DIRC", 2, FILES)
    assert hashlib.sha1(native[:-20]).digest() == native[-20:]
    # Threads=1 keeps Git from emitting an EOIE trailer. Baseline has no FSMN.
    assert b"EOIE" not in native[-64:-20]
    payload = native[:-20] + extension
    candidate = index.with_name("fixture-candidate")
    candidate.write_bytes(payload + hashlib.sha1(payload).digest())
    backdate(candidate)
    os.replace(candidate, index)
    ms = millis(start)
    record = inspect(index)
    assert record["FSMN"]["valid_entries"] == FILES
    return ms, record["FSMN"]


def query(repo):
    out, trace, ms = alternate(repo, None, "--no-optional-locks", *STATUS, instrument=True)
    events = [json.loads(line) for line in trace.splitlines() if line.startswith("{")]
    params = {e.get("key"): e.get("value") for e in events if e["event"] == "data"}
    return {
        "ms_with_trace": ms,
        "modified_paths": sorted(os.fsdecode(line[3:]) for line in out.split(b"\x00")[:-1]),
        "status_codes": sorted(os.fsdecode(line[:2]) for line in out.split(b"\x00")[:-1]),
        "full_invalidation": str(params.get("query/trivial-response", "0")) == "1",
        "applied_event_count": int(params.get("apply_count", 0)),
        "path_invalidations": trace.count("fsmonitor_refresh_callback INV: "),
        "target_invalidated_by_path": f"INV: '{TARGET}'" in trace,
    }


def independent_status(repo):
    oracle = repo / ".git" / "fixture-oracle"
    alternate(repo, oracle, "read-tree", "HEAD", override_monitor=True)
    out, _, _ = alternate(repo, oracle, "--no-optional-locks", *STATUS, override_monitor=True)
    oracle.unlink()
    return sorted(os.fsdecode(line[3:]) for line in out.split(b"\x00")[:-1])


def inspect_daemon(repo, running):
    cp, _ = git(repo, "fsmonitor--daemon", "status", check=False)
    assert (cp.returncode == 0) == running


def start_daemon(repo):
    _, ms = git(repo, "fsmonitor--daemon", "start")
    inspect_daemon(repo, True)
    return ms


def stop_daemon(repo):
    git(repo, "fsmonitor--daemon", "stop", check=False)
    inspect_daemon(repo, False)


def prepare_round(repo, index):
    time.sleep((0.025 - time.time() % 1) % 1)
    second = time.time_ns() // NS
    stamp = second * NS + 1_000_000
    for name in PATHS:
        os.utime(repo / name, ns=(stamp, stamp))
    git(repo, "-c", "core.fsmonitor=false", "add", "--", *PATHS)
    assert git(repo, "-c", "core.fsmonitor=false", "diff", "--cached", "--name-only")[0].stdout == b""
    record = inspect(index)
    assert record["FSMN"] is None
    assert all(v["mtime_ns"] == stamp for v in record["targets"].values())
    return index.read_bytes()


def trial(repo, index, alt, entries, originals, scenario):
    native = prepare_round(repo, index)
    row = {"scenario": scenario}
    change = lambda: row.setdefault("mutation", edit(repo / TARGET, originals[TARGET][0][0],
                          mode=scenario == "mode_after_proof",
                          same_second=scenario not in {"restart_after_proof", "stopped_after_proof"}))
    if scenario == "before_token":
        change()
    extension, row["token"] = fsmn_from_empty(repo, alt)
    if scenario == "between_token_and_proof":
        change()
    callback = change if scenario == "after_target_verified" else None
    mismatches, row["proof"] = verify(repo, entries, callback)
    row["proof"]["rejected_paths"] = mismatches
    if scenario in {"before_token", "between_token_and_proof"}:
        assert mismatches == [TARGET] and inspect(index)["FSMN"] is None
        assert independent_status(repo) == [TARGET]
        row["installed"] = False
    else:
        assert not mismatches
        if scenario in {"after_proof", "mode_after_proof", "restart_after_proof"}:
            change()
        if scenario in {"restart_after_proof", "stopped_after_proof"}:
            stop_daemon(repo)
            if scenario == "restart_after_proof":
                row["daemon_restart_ms"] = start_daemon(repo)
            else:
                change()
                inspect_daemon(repo, False)
        row["install_ms"], row["installed_FSMN"] = install(index, native, extension)
        row["installed"] = True
        row["first_status"] = query(repo)
        expected = [] if scenario == "clean" else [TARGET]
        assert row["first_status"]["modified_paths"] == independent_status(repo) == expected
        if scenario in {"restart_after_proof", "stopped_after_proof"}:
            assert row["first_status"]["full_invalidation"]
            inspect_daemon(repo, True)
        elif expected:
            assert row["first_status"]["target_invalidated_by_path"]
        if scenario == "clean":
            row["warm_ms"] = [alternate(repo, None, "--no-optional-locks", *STATUS)[2]
                              for _ in range(3)]
    data, mode = originals[TARGET]
    if "mutation" in row:
        path = repo / TARGET
        path.write_bytes(data)
        path.chmod(mode)
    # Restore the native index with monitor disabled before the next round.
    index.write_bytes(native)
    assert alternate(repo, None, *STATUS, override_monitor=True)[0] == b""
    return row


def profile(root, source, relaxed):
    repo = root / ("relaxed" if relaxed else "default")
    git(root, "clone", "-q", "--no-checkout", "--shared", source, repo)
    conf = {
        "index.version": "2", "index.skipHash": "false", "index.threads": "1",
        "core.fsmonitor": "true", "core.untrackedCache": "false", "core.splitIndex": "false",
        "core.trustctime": "false" if relaxed else "true",
        "core.checkstat": "minimal" if relaxed else "default",
    }
    for k, v in conf.items():
        git(repo, "config", k, v)
    assert git(repo, "rev-parse", "HEAD^{tree}")[0].stdout.decode().strip() == TREE
    entries = tree_entries(repo)
    index = repo / ".git" / "index"
    alt = repo / ".git" / "fixture-empty"
    try:
        row = {"relaxed": relaxed, "daemon_start_ms": start_daemon(repo)}
        extension, token = fsmn_from_empty(repo, alt)
        _, checkout_ms = git(repo, "-c", "core.fsmonitor=false", "reset", "--hard", "HEAD")
        originals = {name: ((repo / name).read_bytes(), stat.S_IMODE((repo / name).stat().st_mode))
                     for name in PATHS}
        native = index.read_bytes()
        mismatches, proof = verify(repo, entries)
        assert not mismatches
        install_ms, fsmn = install(index, native, extension)
        early = query(repo)
        assert early["modified_paths"] == []
        row["token_before_materialization"] = {
            "token": token, "materialize_ms": checkout_ms, "proof": proof,
            "install_ms": install_ms, "installed_FSMN": fsmn, "first_status": early,
        }
        index.write_bytes(native)
        scenarios = (
            "clean", "before_token", "between_token_and_proof", "after_target_verified",
            "after_proof", "mode_after_proof", "restart_after_proof", "stopped_after_proof",
        )
        row["trials"] = [trial(repo, index, alt, entries, originals, s) for s in scenarios]
    finally:
        stop_daemon(repo)
    row["daemon_stopped_confirmed"] = True
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    a = parser.parse_args()
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard == resource.RLIM_INFINITY or hard >= 1024:
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1024), hard))
    with tempfile.TemporaryDirectory(prefix="anton-fsm-bootstrap-", dir="/private/tmp") as temp:
        root = Path(temp)
        device = subprocess.check_output(["/bin/df", "-P", root], text=True).splitlines()[-1].split()[0]
        assert "APFS" in subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
        result = {
            "git": git(root, "--version")[0].stdout.decode().strip(),
            "macos": subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
            "filesystem": "APFS", "fixture_tree": TREE, "entry_count": FILES,
            "profiles": [profile(root, a.fixture.resolve(), relaxed) for relaxed in (False, True)],
        }
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
