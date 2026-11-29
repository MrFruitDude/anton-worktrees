"""Measure the page cache and user reads after native checkout and before Git status."""

import ctypes
import itertools
import mmap
from pathlib import Path
import time

from device_io import delta

ORDER = tuple(itertools.permutations(("native", "plain", "advice")))


def residency(files):
    """mincore does not touch file contents. MAP_PRIVATE allows ctypes to obtain the address."""
    library = ctypes.CDLL(None, use_errno=True)
    resident = total = 0
    for path in files:
        with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_COPY) as mapping:
            count = (len(mapping) + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            flags = (ctypes.c_ubyte * count)()
            address = ctypes.addressof(ctypes.c_char.from_buffer(mapping))
            if library.mincore(ctypes.c_void_p(address), ctypes.c_size_t(len(mapping)), flags):
                raise OSError(ctypes.get_errno(), "mincore")
            resident += sum(flag & 1 for flag in flags)
            total += count
    return [resident, total]


def probe(paths, digests, sample):
    # Let submitted I/O settle while all four checkouts remain unopened.
    initial = sample()
    time.sleep(0.25)
    quiet = sample()
    files = [path / name for path in paths for name in digests]
    resident = residency(files)
    reads = []
    for files in ([paths[0] / next(iter(digests))], [paths[1] / name for name in digests]):
        before = sample()
        start = time.monotonic_ns()
        for path in files:
            assert len(Path(path).read_bytes()) == 1048576
        elapsed = (time.monotonic_ns() - start) / 1e6
        reads.append(dict(ms=elapsed, device=delta(before, sample())))
    return dict(quiet=delta(initial, quiet), resident=resident, reads=reads)
