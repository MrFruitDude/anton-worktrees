"""Assemble a native pack with working files as physical donors. Disposable fixtures only."""
import fcntl
import os
from pathlib import Path
import struct


PAGE = 4096
CLONERANGE = 0x4020940d


def clone(src, target, start, length, where):
    assert all(n % PAGE == 0 for n in (start, length, where)) and length
    fcntl.ioctl(target, CLONERANGE, struct.pack("=qQQQ", src.fileno(), start, length, where))


def rebuild(original, destination, rows, sources):
    frames = {}
    reused = copied = payload = 0
    with original.open("rb", buffering=0) as raw, destination.open("x+b", buffering=0) as output:
        def framing(start, end):
            nonlocal reused, copied
            # A full gap may include a suffix of the previous blob and the next aligned block header.
            while start < end:
                stop = min((start // PAGE + 1) * PAGE, end)
                data = os.pread(raw.fileno(), stop-start, start)
                assert len(data) == stop-start
                if len(data) == PAGE and data in frames:
                    clone(output, output, frames[data], PAGE, start)
                    reused += 1
                else:
                    assert os.pwrite(output.fileno(), data, start) == len(data)
                    copied += len(data)
                    if len(data) == PAGE:
                        frames[data] = start
                start = stop

        previous = 0
        handles = {oid: Path(path).open("rb", buffering=0) for oid, path in sources.items()}
        try:
            for oid, pos, offset, length in rows:
                assert pos >= previous
                framing(previous, pos)
                clone(handles[oid], output, offset, length, pos)
                payload += length
                previous = pos + length
            framing(previous, original.stat().st_size)
            output.truncate(original.stat().st_size)
            os.fsync(output.fileno())
        finally:
            for f in handles.values():
                f.close()
    return dict(shared_payload_bytes=payload, cloned_header_pages=reused, framing_bytes_copied=copied,
                cached_distinct_full_frames=len(frames))
