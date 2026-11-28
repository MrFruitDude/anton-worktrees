"""Benchmark bounded worktree deduplication with independent FIEMAP measurements."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import random
import statistics
import struct
import subprocess
import tempfile
import time

from linux_worker import DEFAULT_BYTES, DEFAULT_FILES, scan

FIEMAP_IOCTL = 0xC020660B
FIEMAP_HEADER = struct.Struct("=QQIIII")
FIEMAP_EXTENT = struct.Struct("=QQQQQIIII")
FIEMAP_FLAG_SYNC = 1
FIEMAP_EXTENT_LAST = 1
FIEMAP_EXTENT_UNSUPPORTED = 0x1F8E


def extents(path):
    """Read addressable uncompressed Btrfs extents, including shared offsets."""
    count = 128
    buffer_size = FIEMAP_HEADER.size + count * FIEMAP_EXTENT.size
    start = 0
    with path.open("rb") as handle:
        while True:
            request = bytearray(buffer_size)
            FIEMAP_HEADER.pack_into(request, 0, start, (1 << 64) - 1 - start,
                                    FIEMAP_FLAG_SYNC, 0, count, 0)
            fcntl.ioctl(handle, FIEMAP_IOCTL, request, True)
            _, _, _, mapped, _, _ = FIEMAP_HEADER.unpack_from(request)
            if mapped == 0:
                return
            for index in range(mapped):
                entry = FIEMAP_HEADER.size + index * FIEMAP_EXTENT.size
                logical, physical, length, _, _, flags, *_ = FIEMAP_EXTENT.unpack_from(request, entry)
                if physical == 0 or flags & FIEMAP_EXTENT_UNSUPPORTED:
                    raise ValueError(f"FIEMAP cannot measure uncompressed physical ranges for {path}")
                yield physical, physical + length
            if flags & FIEMAP_EXTENT_LAST:
                return
            start = logical + length


def unique_extent_bytes(paths):
    end = total = 0
    for first, last in sorted(extent for path in paths for extent in extents(path)):
        if last > end:
            total += last - max(end, first)
            end = last
    return total


def git(path, *args):
    subprocess.run(["git", "-C", os.fspath(path), *args], check=True, stdout=subprocess.DEVNULL)


def trial(parent, files, size_kib, trees, seed, max_files, max_bytes):
    with tempfile.TemporaryDirectory(dir=parent, prefix="strata-bench-") as name:
        base = Path(name)
        repo = base / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "config", "user.name", "Benchmark")
        git(repo, "config", "user.email", "bench@example.invalid")
        payloads = [Path("payloads") / f"{index:05}.bin" for index in range(files)]
        (repo / "payloads").mkdir()
        generator = random.Random(seed)
        for payload in payloads:
            (repo / payload).write_bytes(generator.randbytes(size_kib * 1024))
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "synthetic")
        copies = [repo]
        checkout_start = time.perf_counter()
        for index in range(trees):
            copy = base / f"tree-{index:02}"
            git(repo, "worktree", "add", "--detach", "-q", str(copy), "HEAD")
            copies.append(copy)
        checkout_seconds = time.perf_counter() - checkout_start
        paths = [root / payload for root in copies for payload in payloads]
        before = unique_extent_bytes(paths)
        slices = []
        total_start = time.perf_counter()
        while True:
            started = time.perf_counter()
            result = scan(repo, max_files, max_bytes, base / "state")
            slices.append(dict(result, elapsed_seconds=time.perf_counter() - started))
            if result["status"] == "complete":
                break
            if not result["limited"] or len(slices) > len(paths) * 2:
                raise RuntimeError(f"deduplication did not finish: {result}")
        total_seconds = time.perf_counter() - total_start
        after = unique_extent_bytes(paths)
        idle = []
        for _ in range(10):
            started = time.perf_counter()
            result = scan(repo, max_files, max_bytes, base / "state")
            idle.append(time.perf_counter() - started)
            if result["status"] != "idle" or result["files_checked"] or result["reindexed_worktrees"]:
                raise RuntimeError(f"idle worker did more work: {result}")
        if not 0 < after < before:
            raise RuntimeError(f"FIEMAP did not show additional physical extent sharing: {before} -> {after}")
        return dict(seed=seed, trees_including_main=len(copies), logical_payload_bytes=len(paths) * size_kib * 1024,
                    unique_physical_extent_bytes_before=before, unique_physical_extent_bytes_after=after,
                    physical_extent_reduction_ratio=before / after, native_checkout_seconds=checkout_seconds,
                    cold_first_slice_seconds=slices[0]["elapsed_seconds"], cold_total_seconds=total_seconds,
                    slices=slices, idle_median_seconds=statistics.median(idle), idle_max_seconds=max(idle))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, default=Path.home())
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--files", type=int, default=128)
    parser.add_argument("--size-kib", type=int, default=128)
    parser.add_argument("--trees", type=int, default=10, help="number of linked worktrees")
    parser.add_argument("--max-files", type=int, default=DEFAULT_FILES)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_BYTES)
    args = parser.parse_args()
    rounds = [trial(args.parent.resolve(), args.files, args.size_kib, args.trees, index,
                    args.max_files, args.max_bytes) for index in range(args.rounds)]
    print(json.dumps(dict(platform=os.uname().release, files_per_tree=args.files,
                          size_kib=args.size_kib, max_files=args.max_files,
                          max_bytes=args.max_bytes, rounds=rounds), indent=2))


if __name__ == "__main__":
    main()
