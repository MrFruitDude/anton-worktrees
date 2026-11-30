"""Time real reads from one linked worktree after verifying page-cache eviction."""
import ctypes
import hashlib
import mmap
import os
import resource
import subprocess
from pathlib import Path
import time


def device():
    values = list(map(int, Path("/sys/block/vdb/stat").read_text().split()))
    return values[0], values[2] * 512


def residency(path):
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_COPY) as mapping:
        pages = (len(mapping) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        resident = (ctypes.c_ubyte * pages)()
        pointer = ctypes.addressof(ctypes.c_char.from_buffer(mapping))
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.mincore(ctypes.c_void_p(pointer), ctypes.c_size_t(len(mapping)), resident):
            raise OSError(ctypes.get_errno(), "mincore")
        return sum(x & 1 for x in resident)


def evict(paths):
    for path in paths:
        with path.open("rb") as f:
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    pages = sum(residency(path) for path in paths)
    assert pages == 0, f"{pages} resident pages after eviction"
    return pages


def read(paths, size):
    rows = []
    ops, amount = device()
    start, cpu = time.monotonic_ns(), time.process_time_ns()
    for path in paths:
        with path.open("rb", buffering=0) as f:
            rows.append(f.read(size))
    wall, used = time.monotonic_ns() - start, time.process_time_ns() - cpu
    ops_after, amount_after = device()
    return ([hashlib.sha256(data).hexdigest() for data in rows],
            dict(wall_us=wall / 1000, cpu_us=used / 1000, bytes=sum(map(len, rows)),
                 device_read_ops=ops_after - ops, device_read_bytes=amount_after - amount))


def observe(trees, pack, files):
    watches = [tree / oid for tree in trees for oid in files]
    all_files = [pack, *watches]
    expected = [meta["sha256"] for meta in files.values()]
    first = next(iter(files))
    with (Path("/bench/input") / first).open("rb") as f:
        first_sha = hashlib.sha256(f.read(4096)).hexdigest()
    samples = []
    # Distinct linked worktrees, same committed file contents on each route.
    for pos in (1, 5, 9):
        paths = [trees[pos] / oid for oid in files]
        evict(all_files)
        prefixes, first_sample = read(paths[:1], 4096)
        assert prefixes == [first_sha]
        evict(all_files)
        checks, cold = read(paths, -1)
        assert checks == expected
        warm_pages = sum(residency(path) for path in paths)
        checks, warm = read(paths, -1)
        assert checks == expected and warm_pages
        samples.append(dict(linked_tree=pos, cold_resident_pages=0, warm_resident_pages=warm_pages,
                            cold_first_4k=first_sample, cold_all=cold, warm_all=warm))
    return samples


def read_objects(repo, env, files):
    queries = "".join(f"{oid}\n" for oid in files).encode()
    ops, amount = device()
    start = time.monotonic_ns()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    data = subprocess.check_output(["git", "-C", str(repo), "cat-file", "--batch"], env=env, input=queries)
    done = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall = time.monotonic_ns() - start
    end_ops, end_amount = device()
    offset = 0
    for oid, meta in files.items():
        header = f"{oid} blob {meta['size']}\n".encode()
        assert data.startswith(header, offset)
        begin = offset + len(header)
        offset = begin + meta["size"]
        assert hashlib.sha256(data[begin:offset]).hexdigest() == meta["sha256"]
        assert data[offset:offset + 1] == b"\n"
        offset += 1
    assert offset == len(data)
    used = (done.ru_utime - cpu.ru_utime) + (done.ru_stime - cpu.ru_stime)
    return dict(wall_us=wall / 1000, git_cpu_us=used * 1e6,
                payload_bytes=sum(m["size"] for m in files.values()),
                device_read_ops=end_ops - ops, device_read_bytes=end_amount - amount)


def observe_objects(trees, pack, files, env):
    # Hold metadata warm. Evict both pack and checkout pages to avoid a reflink-cache bias.
    paths = [pack, *(tree / oid for tree in trees for oid in files)]
    samples = []
    for _ in range(2):
        evict(paths)
        cold = read_objects(trees[0], env, files)
        pages = residency(pack)
        assert pages > 0
        warm = read_objects(trees[0], env, files)
        samples.append(dict(cold_resident_pages=0, warm_pack_pages=pages, cold=cold, warm=warm))
    return samples
