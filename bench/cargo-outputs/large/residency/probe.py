"""Compare eager and cache-resident-only kernel dedup on disposable Btrfs files."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import platform
import random
import struct
import subprocess
import tempfile
import time
from pathlib import Path

LIB = ctypes.CDLL(None, use_errno=True)
PAGE = os.sysconf("SC_PAGE_SIZE")
WINDOW = 4 << 20
SIZE = 3 * WINDOW + 21


def cached(fd, offset, length):
    address = (ctypes.c_uint64 * 2)(offset, length)
    stats = (ctypes.c_uint64 * 5)()
    if LIB.syscall(451, fd, ctypes.byref(address), ctypes.byref(stats), 0) != 0:
        raise OSError(ctypes.get_errno(), "cachestat")
    return stats[0]


def share(src, dst, offset, length):
    arg = bytearray(56)
    struct.pack_into("=QQH", arg, 0, offset, length, 1)
    struct.pack_into("=qQ", arg, 24, dst, offset)
    fcntl.ioctl(src, 0xC0189436, arg, True)
    amount, status = struct.unpack_from("=Qi", arg, 40)
    assert status in (0, 1), status
    return amount


def proc_reads():
    return int(
        next(
            l
            for l in Path("/proc/self/io").read_text().splitlines()
            if l.startswith("read_bytes:")
        ).split()[1]
    )


def trial(root, policy, state, data):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        a, b = (Path(tmp) / n for n in ("a", "b"))
        for p in (a, b):
            p.write_bytes(data)
        if state == "different":
            with b.open("r+b") as handle:
                handle.write(b"x" if data[0] != 120 else b"y")
        before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (a, b)]
        plus = []
        with a.open("rb") as aa, b.open("r+b") as bb:
            src, dst = aa.fileno(), bb.fileno()
            if state != "dirty":
                for fd in (src, dst):
                    os.fsync(fd)
            if state in ("cold", "partial"):
                for fd in (src, dst):
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                    if state == "partial":
                        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
                        assert len(os.pread(fd, WINDOW, 0)) == WINDOW
            measurement = proc_reads(), time.process_time_ns(), time.perf_counter_ns()
            for start in range(0, SIZE, WINDOW):
                length = min(SIZE - start, WINDOW)
                pages = (length + PAGE - 1) // PAGE
                counts = [cached(fd, start, length) for fd in (src, dst)]
                skip = policy == "resident" and min(counts) < pages
                accepted = 0 if skip else share(src, dst, start, length)
                plus.append(
                    {
                        "pages": pages,
                        "resident": counts,
                        "skipped": skip,
                        "accepted": accepted,
                    }
                )
            wall = time.perf_counter_ns() - measurement[2]
            cpu = time.process_time_ns() - measurement[1]
            read = proc_reads() - measurement[0]
        assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (a, b)] == before
        assert a.stat().st_ino != b.stat().st_ino
        with b.open("r+b") as handle:
            first = handle.read(1)
            handle.seek(0)
            handle.write(bytes([first[0] ^ 1]))
        assert hashlib.sha256(a.read_bytes()).hexdigest() == before[0]
        return {
            "policy": policy,
            "state": state,
            "windows": plus,
            "cpu_ns": cpu,
            "wall_ns": wall,
            "process_read_bytes": read,
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("scratch", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    assert not a.output.exists()
    assert platform.machine() == "x86_64"
    assert (
        subprocess.check_output(
            ["findmnt", "-T", a.scratch, "-no", "FSTYPE"], text=True
        ).strip()
        == "btrfs"
    )
    data = random.Random(737).randbytes(SIZE)
    runs = []
    for pair, policies in enumerate((("eager", "resident"), ("resident", "eager"))):
        for state in ("warm", "cold", "partial", "dirty", "different"):
            for policy in policies:
                runs.append(trial(a.scratch, policy, state, data) | {"pair": pair})
    a.output.write_text(
        json.dumps(
            {"kernel": os.uname().release, "page_size": PAGE, "runs": runs}, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
