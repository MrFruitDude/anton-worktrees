"""Qualify resident-only Cargo ranges through maintain on x86-64 Linux Btrfs."""

import argparse
import ctypes as c
import errno
import json
import os
from pathlib import Path
import platform
import random
import subprocess
import tempfile

from bun_large_rescan import layout, snapshot

LIBC = c.CDLL(None, use_errno=True)
CACHESTAT = 451
PAGE = os.sysconf("SC_PAGE_SIZE")
WINDOW = 4 << 20
LIMIT = 16 << 20
SIZE = 5 * WINDOW + 21
COLD = "large_bytes_skipped_cold"
UNAVAILABLE = "large_bytes_deferred_cache_probe"
COUNTERS = [
    "bytes_submitted",
    "bytes_accepted",
    "bytes_skipped_mapped_shared",
    "bytes_skipped_verified_pair",
    "ioctl_calls",
    "large_different_ranges",
    COLD,
    UNAVAILABLE,
]


def resident_pages(fd, offset, length):
    region = (c.c_uint64 * 2)(offset, length)
    counts = (c.c_uint64 * 5)()
    if LIBC.syscall(CACHESTAT, fd, c.byref(region), c.byref(counts), 0):
        raise OSError(c.get_errno(), "cachestat")
    return counts[0]


class Filter(c.Structure):
    _fields_ = [("code", c.c_uint16), ("jt", c.c_uint8), ("jf", c.c_uint8), ("k", c.c_uint32)]


class FilterProgram(c.Structure):
    _fields_ = [("len", c.c_uint16), ("filter", c.POINTER(Filter))]


def deny_cachestat(error):
    instructions = (Filter * 4)(
        Filter(0x20, 0, 0, 0),  # load syscall number
        Filter(0x15, 0, 1, CACHESTAT),  # jump over the errno result for all other syscalls
        Filter(6, 0, 0, 0x00050000 | error),
        Filter(6, 0, 0, 0x7FFF0000),
    )
    program = FilterProgram(len(instructions), instructions)
    if LIBC.prctl(38, 1, 0, 0, 0) or LIBC.prctl(22, 2, c.byref(program), 0, 0):
        raise OSError(c.get_errno(), "seccomp")


def trial(base, binary, state, content):
    repo, peer = base / "source", base / "peer"
    env = {
        "HOME": str(base),
        "PATH": os.defpath,
        "STRATA_HOME": str(base / "state"),
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def cmd(*args):
        return subprocess.check_output(args, env=env, text=True, timeout=60)

    def maintain(enabled=True, resident=True, denied=None, bun=False):
        switches = {
            "STRATA_CARGO_OUTPUTS": str(int(enabled)),
            "STRATA_CARGO_LARGE_RESIDENT_ONLY": str(int(resident)),
            "STRATA_BUN_OUTPUTS": str(int(bun)),
        }
        with subprocess.Popen(
            [binary, "maintain"],
            env=env | switches,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            preexec_fn=(lambda: deny_cachestat(denied)) if denied else None,
        ) as process:
            output = process.stdout.read()
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
            io = dict(
                line.split(": ", 1)
                for line in Path(f"/proc/{process.pid}/io").read_text().splitlines()
            )
            assert process.wait() == 0, output
        return json.loads(output), int(io["read_bytes"])

    cmd("git", "init", "-qb", "main", repo)
    (repo / ".gitignore").write_text("/target/\n/node_modules/\n")
    cmd("git", "-C", repo, "add", ".gitignore")
    cmd("git", "-C", repo, "-c", "user.name=Fixture", "-c",
        "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    cmd("git", "-C", repo, "worktree", "add", "-q", "--detach", peer)
    cmd(binary, "register", repo)
    assert "cargo_outputs" not in maintain(enabled=False)[0]

    relatives = [Path("target/debug/deps/libcandidate-1234abcd.rlib")]
    controls = state == "scoped"
    if controls:
        relatives += [
            Path("target/debug/deps/libsmall-1234abcd.rmeta"),
            Path("node_modules/.bun/pkg@1.0.0/node_modules/pkg/large"),
        ]
    paths = [[root / relative for root in (repo, peer)] for relative in relatives]
    sizes = [SIZE, 128 << 10, SIZE]
    for index, pair in enumerate(paths):
        for file in pair:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content[:sizes[index]])
        if state == "different":
            with pair[1].open("r+b") as handle:
                handle.write(bytes([content[0] ^ 1]))
        assert layout(pair[0]) != layout(pair[1])
    originals = [[snapshot(file) for file in pair] for pair in paths]
    inodes = [[file.stat().st_ino for file in pair] for pair in paths]
    for left, right in inodes:
        assert left != right

    denied = {"eacces": errno.EACCES, "enosys": errno.ENOSYS}.get(state)
    segments = [(pos, min(WINDOW, SIZE - pos)) for pos in range(0, SIZE, WINDOW)]
    expected = {
        "warm": (SIZE, SIZE, 0, 0),
        "cold": (0, 0, SIZE, 0),
        "partial": (2 * WINDOW + 21, 2 * WINDOW + 21, 3 * WINDOW, 0),
        "different": (SIZE, SIZE - WINDOW, 0, 0),
        "eager": (SIZE, SIZE, 0, 0),
        "scoped": (128 << 10, 128 << 10, SIZE, 0),
    }
    with os.fdopen(os.open(paths[0][0], os.O_RDONLY | os.O_NOATIME), "rb") as left, os.fdopen(
        os.open(paths[0][1], os.O_RDONLY | os.O_NOATIME), "rb"
    ) as right:
        descriptors = [left.fileno(), right.fileno()]
        for index, fd in enumerate(descriptors):
            if state in {"cold", "partial", "eager", "scoped"} or denied:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            if state == "partial":
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
                warm = [0, 4, 5] if index == 0 else [0, 2, 4, 5]
                for part in warm:
                    pos, size = segments[part]
                    assert len(os.pread(fd, size, pos)) == size
        before = [[resident_pages(fd, pos, n) for pos, n in segments] for fd in descriptors]
        full_pages = [(n + PAGE - 1) // PAGE for _, n in segments]
        if state == "partial":
            assert before == [
                [full_pages[0], 0, 0, 0, full_pages[4], full_pages[5]],
                [full_pages[0], 0, full_pages[2], 0, full_pages[4], full_pages[5]],
            ], before
        elif state in {"warm", "different"}:
            assert before == [full_pages, full_pages], before
        else:
            assert before == [[0] * len(segments)] * 2, before
        passes = []
        for _ in range(12):
            row, read_bytes = maintain(resident=state != "eager", denied=denied, bun=controls)
            buckets = list(row["cargo_outputs"].values())
            if controls:
                buckets.append(row["bun_outputs"])
            assert sum(
                bucket.get(key, 0) for bucket in buckets
                for key in ("bytes_submitted", "bytes_skipped_mapped_shared",
                            "bytes_skipped_verified_pair", COLD, UNAVAILABLE)
            ) <= LIMIT
            assert max(bucket.get("large_max_window_bytes", 0) for bucket in buckets) <= WINDOW
            passes.append({"read_bytes": read_bytes, "row": row})
            if not row["limited"]:
                break
        else:
            raise AssertionError("large-range cursor did not drain")
        assert len(passes) >= 2 and passes[0]["row"]["limited"], passes
        after = [[resident_pages(fd, pos, n) for pos, n in segments] for fd in descriptors]
        if state in {"cold", "partial", "scoped"} or denied:
            for prior, current in zip(before, after):
                assert all(a == 0 for b, a in zip(prior, current) if b == 0), (before, after)

    totals = {
        key: sum(
            bucket.get(key, 0)
            for call in passes for bucket in call["row"]["cargo_outputs"].values()
        )
        for key in COUNTERS
    }
    totals["large_max_window_bytes"] = max(
        bucket.get("large_max_window_bytes", 0)
        for call in passes for bucket in call["row"]["cargo_outputs"].values()
    )
    assert tuple(
        totals[key] for key in ("bytes_submitted", "bytes_accepted", COLD, UNAVAILABLE)
    ) == ((0, 0, 0, SIZE) if denied else expected[state]), totals
    assert totals["large_different_ranges"] == int(state == "different"), totals
    if state in {"warm", "eager"}:
        assert layout(paths[0][0]) == layout(paths[0][1])
    if controls:
        assert sum(call["row"]["bun_outputs"]["bytes_accepted"] for call in passes) == SIZE
        assert all(COLD not in call["row"]["bun_outputs"] for call in passes)
    for index, pair in enumerate(paths):
        assert [snapshot(file) for file in pair] == originals[index]
        assert [file.stat().st_ino for file in pair] == inodes[index]
        with pair[1].open("r+b") as changed:
            offset = min(WINDOW, sizes[index]) - 1
            changed.seek(offset)
            changed.write(bytes([content[offset] ^ 1]))
        assert snapshot(pair[0]) == originals[index][0]

    return {"case": state, "cached_before": before, "cached_after": after, "totals": totals,
            "process_read_bytes": sum(call["read_bytes"] for call in passes), "passes": passes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("binary", "scratch", "output"):
        parser.add_argument("--" + arg, type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    assert platform.machine() == "x86_64"
    assert subprocess.check_output(["findmnt", "-T", args.scratch, "-no", "FSTYPE"],
                                   text=True).strip() == "btrfs"
    content = random.Random(377).randbytes(SIZE)
    results = []
    for case in ("warm", "cold", "partial", "different", "eacces", "enosys", "eager", "scoped"):
        with tempfile.TemporaryDirectory(dir=args.scratch) as name:
            result = trial(Path(name), args.binary, case, content)
        results.append(result)
        print(case, result["totals"], result["process_read_bytes"], flush=True)
    args.output.write_text(json.dumps({"kernel": platform.release(), "page_size": PAGE,
                                       "cases": results}, indent=2) + "\n")


if __name__ == "__main__":
    main()
