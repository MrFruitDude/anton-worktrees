"""Real linked-worktree Btrfs sweeps for the large Bun rescan research."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import sqlite3
import struct
import subprocess
import tempfile
import time

FILE_BYTES = 66_123_120
BUDGET = 16 << 20
WINDOW = 4 << 20
SLICE = 64 << 10
PACKAGE = Path("node_modules/.bun/pkg@1.0.0/node_modules/pkg")
COUNTERS = ("bytes_submitted", "bytes_accepted", "bytes_skipped_mapped_shared",
            "bytes_skipped_verified_pair", "ioctl_calls", "large_different_ranges",
            "large_invalidated_pairs", "worker_cpu_ms", "wall_ms")


def snapshot(path):
    data = path.stat()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as file:
        return (hashlib.file_digest(file, "sha256").hexdigest(), data.st_mode,
                data.st_uid, data.st_gid, data.st_nlink, data.st_size,
                data.st_atime_ns, data.st_mtime_ns, data.st_ctime_ns)


def write(path, content, encoded):
    path.touch()
    if encoded:
        os.setxattr(path, "btrfs.compression", b"zstd")
    with path.open("wb") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())


def layout(path, *, start=0, length=(1 << 64) - 1):
    capacity = 1024
    buf = bytearray(32 + 56 * capacity)
    struct.pack_into("=QQIIII", buf, 0, start, length, 1, 0, capacity, 0)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as file:
        fcntl.ioctl(file, 0xc020660b, buf, True)
    count, = struct.unpack_from("=I", buf, 20)
    assert 0 < count < capacity
    return [struct.unpack_from("=QQQ16xI", buf, 32 + 56 * i) for i in range(count)]


def slice_copy(backing, file, offset, file_offset):
    with backing.open("rb") as source, file.open("r+b") as dest:
        fcntl.ioctl(dest, 0x4020940d, struct.pack("=qQQQ", source.fileno(),
                                                 offset, SLICE, file_offset))
        os.fsync(dest.fileno())


def elapsed_cpu():
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    return cpu.ru_utime + cpu.ru_stime


def measure(root, binary, encoded, payload, alias_only=False):
    root.mkdir()
    home, state, src, dst = (root / name for name in ("home", "state", "main", "linked"))
    home.mkdir()
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": os.defpath,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "LANG": "C"}

    def run(*args, enabled=False):
        return subprocess.run(args, env=env | ({"STRATA_BUN_OUTPUTS": "1"} if enabled else {}),
                              check=True, capture_output=True, text=True, timeout=45).stdout

    run("git", "init", "-qb", "main", src)
    (src / ".gitignore").write_text("node_modules/\n")
    (src / "tracked").write_text("A clean commit.\n")
    run("git", "-C", src, "add", ".")
    run("git", "-C", src, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "Fixture")
    run("git", "-C", src, "worktree", "add", "-qb", "linked", dst)
    (dst / "tracked").write_text("An intentional dirty worktree.\n")
    status = run("git", "-C", dst, "status", "--porcelain")
    left, right = (tree / PACKAGE / "payload" for tree in (src, dst))
    for file in (left, right):
        file.parent.mkdir(parents=True)
        write(file, payload, encoded)
    before_maps = layout(left), layout(right)
    assert before_maps[0] != before_maps[1]
    assert all(bool(extent[3] & 8) == encoded for extents in before_maps for extent in extents)
    backing = None
    if alias_only:
        backing = root / "encoded-backing"
        write(backing, b"A" * SLICE + b"B" * SLICE, True)
        assert len(layout(backing)) == 1
        for file in (left, right):
            slice_copy(backing, file, 0, len(payload) - SLICE)
    assert left.stat().st_ino != right.stat().st_ino
    assert snapshot(left)[:1] == snapshot(right)[:1]
    run(binary, "register", src)
    assert "bun_outputs" not in json.loads(run(binary, "maintain"))
    database, = state.rglob("*-v4.sqlite3")

    def sweep(*, force=False):
        if force:
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("UPDATE bun_cursor SET next_scan=0")
        before_stats = snapshot(left), snapshot(right)
        reports = []
        for pass_num in range(12):
            wall_start, cpu_start = time.perf_counter_ns(), elapsed_cpu()
            out = run(binary, "maintain", enabled=True)
            elapsed = {"wall_ms": (time.perf_counter_ns() - wall_start) / 1e6,
                       "worker_cpu_ms": (elapsed_cpu() - cpu_start) * 1000}
            report = json.loads(out)["bun_outputs"]
            assert sum(report[key] for key in (
                "bytes_submitted", "bytes_skipped_mapped_shared", "bytes_skipped_verified_pair",
            )) <= BUDGET
            assert report.get("large_max_window_bytes", 0) <= WINDOW
            reports.append(report | elapsed)
            if not report["limited"]:
                break
        else:
            raise AssertionError("sweep failed to drain")
        assert (snapshot(left), snapshot(right)) == before_stats
        assert run("git", "-C", dst, "status", "--porcelain") == status == " M tracked\n"
        with closing(sqlite3.connect(database)) as db:
            memo_count = db.execute("SELECT count(*) FROM bun_verified_pairs").fetchone()[0]
        return {"total": {name: sum(report.get(name, 0) for report in reports) for name in COUNTERS},
                "passes": reports, "verified_range_records": memo_count}

    initial = sweep()
    unchanged = sweep(force=True)
    assert unchanged["total"]["bytes_submitted"] + unchanged["total"]["bytes_skipped_mapped_shared"] + unchanged["total"]["bytes_skipped_verified_pair"] == len(payload)
    prev = right.stat()
    def tail_byte():
        with right.open("r+b") as file:
            file.seek(-1, os.SEEK_END)
            value = file.read(1)
            file.seek(-1, os.SEEK_END)
            file.write(bytes([value[0] ^ 1]))
            file.flush()
            os.fsync(file.fileno())
    if backing:
        end = len(payload) - SLICE
        before = layout(right, start=end, length=SLICE)
        slice_copy(backing, right, SLICE, end)
        assert layout(right, start=end, length=SLICE) == before, "control must keep the reported encoded map"
    else:
        tail_byte()
    os.utime(right, ns=(prev.st_atime_ns, prev.st_mtime_ns))
    new = right.stat()
    assert (new.st_ino, new.st_size, new.st_mtime_ns) == (prev.st_ino, prev.st_size, prev.st_mtime_ns)
    assert new.st_ctime_ns != prev.st_ctime_ns and snapshot(left)[0] != snapshot(right)[0]
    edit = sweep(force=True)
    assert edit["total"]["large_different_ranges"] == 1
    result = {"cold": initial, "unchanged": unchanged, "same_mtime_edit": edit}
    if alias_only:
        return result

    replacement = root / "replacement"
    write(replacement, payload, encoded)
    os.utime(replacement, ns=(prev.st_atime_ns, prev.st_mtime_ns))
    replacement.replace(right)
    assert right.stat().st_ino != prev.st_ino
    assert snapshot(left)[0] == snapshot(right)[0]
    result["replacement"] = sweep(force=True)
    assert result["replacement"]["total"]["bytes_accepted"] == len(payload)
    assert result["replacement"]["total"]["ioctl_calls"] == (len(payload) + WINDOW - 1) // WINDOW

    stat_before, map_before = right.stat(), layout(right)
    # Force Btrfs to rewrite shared extents without an application byte edit.
    options = ["-czstd"] if encoded else []
    run("btrfs", "filesystem", "defragment", "-f", *options, right)
    stat_after, map_after = right.stat(), layout(right)
    assert map_before != map_after and snapshot(left)[0] == snapshot(right)[0]
    result["defrag_preserved_ctime"] = stat_before.st_ctime_ns == stat_after.st_ctime_ns
    result["defrag"] = sweep(force=True)
    assert result["defrag"]["total"]["bytes_accepted"] > 0
    result["verified"] = "file hashes, metadata and dirty Git state matched before and after every sweep"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--pairs", type=int, default=2)
    args = parser.parse_args()
    assert subprocess.check_output(["stat", "-f", "-c", "%T", args.scratch]).strip() == b"btrfs"
    noise = random.Random(71).randbytes(FILE_BYTES)
    motif = b"this is compressible data for full Btrfs encoded chunks.\n"
    text = (motif * (FILE_BYTES // len(motif) + 1))[:FILE_BYTES]
    rows = []
    for compressed, payload in ((False, noise), (True, text)):
        for block in range(args.pairs):
            arms = ["baseline", "candidate"]
            if block % 2:
                arms.reverse()
            for arm in arms:
                with tempfile.TemporaryDirectory(prefix="strata-physical-rescan-", dir=args.scratch) as tmp:
                    result = measure(Path(tmp) / "case", getattr(args, arm).resolve(), compressed, payload)
                rows.append({"encoded": compressed, "block": block + 1, "arm": arm, **result})
                args.out.write_text(json.dumps(rows, indent=2) + "\n")
    for arm in ("baseline", "candidate"):
        with tempfile.TemporaryDirectory(prefix="strata-physical-alias-", dir=args.scratch) as tmp:
            data = text[:(8 << 20) + SLICE]
            results = measure(Path(tmp) / "case", getattr(args, arm).resolve(), True, data, alias_only=True)
        rows.append({"encoded_alias": True, "arm": arm, **results})
        args.out.write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
