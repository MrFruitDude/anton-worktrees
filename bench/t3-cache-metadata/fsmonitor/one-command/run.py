#!/usr/bin/env python3
"""Compare Git-written and minimal empty alternate indexes on a private APFS fixture."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import stat
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bootstrap import TARGET, alternate, edit, millis, prepare_round, query, tree_entries, verify
from probe import FILES, GIT, NS, STATUS, TREE, backdate, dirty_entries, git, inspect


def running(wt):
    return git(wt, "fsmonitor--daemon", "status", check=False)[0].returncode == 0


def stop(wt):
    git(wt, "fsmonitor--daemon", "stop", check=False)
    assert not running(wt)


def start(wt):
    _, ms = git(wt, "fsmonitor--daemon", "start")
    assert running(wt)
    return ms


def admin_dir(wt):
    return Path(os.fsdecode(git(wt, "rev-parse", "--absolute-git-dir")[0].stdout.strip()))


def parse_token(path):
    data = path.read_bytes()
    assert struct.unpack(">4sII", data[:12]) == (b"DIRC", 2, 0)
    assert hashlib.sha1(data[:-20]).digest() == data[-20:]
    offset = 12
    extension = None
    tags = []
    while offset < len(data) - 20:
        tag, length = struct.unpack_from(">4sI", data, offset)
        tags.append(tag.decode())
        end = offset + 8 + length
        if tag == b"FSMN":
            extension = data[offset:end]
        offset = end
    assert extension and offset == len(data) - 20 and tags.count("FSMN") == 1
    value = extension[8:]
    assert struct.unpack_from(">I", value)[0] == 2
    end = value.index(b"\x00", 4)
    token = value[4:end]
    size, bits = struct.unpack_from(">II", value, end + 1)
    assert token.startswith(b"builtin:") and size == 20 and bits == 0
    assert len(value) == end + 5 + size and not dirty_entries(value[end + 5:])
    return extension, {
        "version": 2, "token_kind": "builtin", "zero_entry_index": True,
        "ewah_bits": bits, "ewah_bytes": size, "extensions": tags,
        "daemon_scope_sha256": hashlib.sha256(token.rsplit(b":", 1)[0]).hexdigest(),
    }


def acquire(wt, admin, method, cold):
    begin = time.perf_counter_ns()
    with tempfile.TemporaryDirectory(prefix="fsm-alt-", dir=admin) as temp:
        alt = Path(temp) / "index"
        result = {"explicit_start_ms": None, "empty_index_ms": None, "status_ms": None}
        if method == "read-tree":
            if cold:
                result["explicit_start_ms"] = start(wt)
            _, _, result["empty_index_ms"] = alternate(wt, alt, "read-tree", "--empty")
        elif method == "synthesized":
            before = time.perf_counter_ns()
            raw = struct.pack(">4sII", b"DIRC", 2, 0)
            alt.write_bytes(raw + hashlib.sha1(raw).digest())
            assert alt.stat().st_size == 32
            result["empty_index_ms"] = millis(before)
        out, _, result["status_ms"] = alternate(wt, alt, *STATUS)
        assert out.count(b"\x00") == FILES
        extension = None
        if alt.is_file():
            extension, result["token"] = parse_token(alt)
    result["setup_ms"] = millis(begin)
    result["daemon_running_after_status"] = running(wt)
    result["alternate_index_persisted"] = extension is not None
    if extension:
        assert result["daemon_running_after_status"]
    return extension, result


def compare_oracle(wt, admin, expected):
    alt = admin / "fsm-oracle"
    alternate(wt, alt, "read-tree", "HEAD", override_monitor=True)
    out, _, _ = alternate(wt, alt, "--no-optional-locks", *STATUS, override_monitor=True)
    alt.unlink()
    assert set(out.split(b"\x00")[:-1]) == expected


def trial(wt, sibling, admin, sibling_admin, entries, method, cold, check_lock):
    index = admin / "index"
    original = (wt / TARGET).read_bytes()
    native = prepare_round(wt, index)
    if cold:
        if running(wt):
            stop(wt)
    elif not running(wt):
        start(wt)
    assert running(wt) != cold
    lock = admin / "index.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, stat.S_IMODE(index.stat().st_mode))
    published = False
    row = {}
    try:
        with os.fdopen(fd, "wb") as stream:
            if check_lock:
                contender, _ = git(wt, "-c", "core.fsmonitor=false", "update-index",
                                   "--force-write-index", check=False)
                assert contender.returncode != 0 and b"index.lock" in contender.stderr
                row["cooperative_writer_refused_with_lock"] = True
            extension, token = acquire(wt, admin, method, cold)
            row.update(token)
            assert index.read_bytes() == native
            if extension is None:
                assert method == "missing"
                return row
            mismatches, row["proof"] = verify(wt, entries)
            assert not mismatches and index.read_bytes() == native
            before = time.perf_counter_ns()
            data = native[:-20] + extension
            stream.write(data + hashlib.sha1(data).digest())
            stream.flush()
            backdate(lock)
            os.fsync(stream.fileno())
        os.replace(lock, index)
        row["install_ms"] = millis(before)
        published = True
    finally:
        if not published:
            lock.unlink()
    result = inspect(index)
    assert result["FSMN"]["valid_entries"] == FILES and result["index_mtime_ns"] == NS
    row["installed_FSMN"] = result["FSMN"]
    row["mutation"] = edit(wt / TARGET, original[0], same_second=False)
    row["edit_status"] = query(wt)
    assert row["edit_status"]["modified_paths"] == [TARGET]
    assert row["edit_status"]["target_invalidated_by_path"] and not row["edit_status"]["full_invalidation"]
    compare_oracle(wt, admin, {b" M " + os.fsencode(TARGET)})
    if check_lock:
        peer_extension, row["sibling_token"] = acquire(sibling, sibling_admin, "synthesized", not running(sibling))
        assert peer_extension
        assert row["sibling_token"]["token"]["daemon_scope_sha256"] != row["token"]["daemon_scope_sha256"]
        sibling_status, _, _ = alternate(sibling, None, "--no-optional-locks", *STATUS)
        assert sibling_status == b"" and (sibling / TARGET).read_bytes() == original
        row["sibling_clean"] = True
    git(wt, "restore", "--staged", "--worktree", "--", TARGET)
    assert query(wt)["modified_paths"] == []
    assert (wt / TARGET).read_bytes() == original
    row["restored_clean"] = True
    return row


def study(root, fixture):
    repo = root / "main"
    git(root, "clone", "-q", "--no-checkout", "--shared", fixture, repo)
    for key, value in {
        "index.version": "2", "index.skipHash": "false", "index.threads": "1",
        "core.fsmonitor": "true", "core.untrackedCache": "false", "core.splitIndex": "false",
        "core.trustctime": "false", "core.checkstat": "minimal",
    }.items():
        git(repo, "config", key, value)
    assert git(repo, "rev-parse", "HEAD^{tree}")[0].stdout.decode().strip() == TREE
    entries = tree_entries(repo)
    wts = []
    try:
        for name in ("work-a", "work-b"):
            path = root / name
            wts.append(path)
            git(repo, "worktree", "add", "--quiet", "-b", name, path, "HEAD")
        admins = [admin_dir(wt) for wt in wts]
        assert len(set(admins)) == 2 and all(p.parent == repo / ".git" / "worktrees" for p in admins)
        pairs = []
        for block in range(4):
            for cold in ((True, False) if block % 2 == 0 else (False, True)):
                arm = (block + cold) % 2
                order = ("read-tree", "synthesized") if block % 2 == 0 else ("synthesized", "read-tree")
                if block < 2:
                    order = (*order, "missing")
                else:
                    order = ("missing", *order)
                for method in order:
                    lock_control = block < 2 and method == "synthesized"
                    result = trial(wts[arm], wts[1-arm], admins[arm], admins[1-arm], entries,
                                   method, cold, lock_control)
                    pairs.append({"block": block + 1, "cold_daemon": cold, "worktree": arm,
                                  "method": method, **result})
    finally:
        for wt in reversed(wts + [repo]):
            if wt.exists():
                stop(wt)
    return {"rows": pairs, "scoped_daemons_stopped": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    a = parser.parse_args()
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard == resource.RLIM_INFINITY or hard >= 1024:
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 1024), hard))
    with tempfile.TemporaryDirectory(prefix="anton-fsm-one-", dir="/private/tmp") as temp:
        root = Path(temp)
        device = subprocess.check_output(["/bin/df", "-P", root], text=True).splitlines()[-1].split()[0]
        assert "APFS" in subprocess.check_output(["/usr/sbin/diskutil", "info", device], text=True)
        result = {
            "git": git(root, "--version")[0].stdout.decode().strip(),
            "macos": subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip(),
            "filesystem": "APFS", "fixture_tree": TREE, **study(root, a.fixture.resolve()),
        }
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
