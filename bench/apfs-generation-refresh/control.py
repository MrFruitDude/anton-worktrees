"""Observe APFS data-generation changes while writers and mappings remain open."""

import argparse
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import platform
import struct
import tempfile

LIBC = ctypes.CDLL(None, use_errno=True)
MASK = 0x80080000
ATTRS = struct.pack("=HH5I", 5, 0, MASK, 0, 0, 0, 0)


def snapshot(fd):
    out = ctypes.create_string_buffer(64)
    if LIBC.fgetattrlist(fd, ATTRS, out, len(out), 0x20):
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    size, common, *unused = struct.unpack_from("=6I", out.raw)
    if size != 28 or common != MASK:
        raise RuntimeError((size, common))
    f = os.fstat(fd)
    return dict(
        gen=struct.unpack_from("=I", out.raw, 24)[0],
        inode=f.st_ino,
        dev=f.st_dev,
        mode=f.st_mode,
        size=f.st_size,
        mtime=f.st_mtime_ns,
        digest=hashlib.sha256(os.pread(fd, f.st_size, 0)).hexdigest(),
    )


def run(root):
    p = root / "candidate"
    src = root / "source"
    initial = hashlib.shake_256(b"source").digest(131072)
    src.write_bytes(initial)
    if LIBC.clonefile(os.fsencode(src), os.fsencode(p), 0):
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    with p.open("rb", buffering=0) as reader:
        original = p.stat()
        old = snapshot(reader.fileno())
        rows = []

        def take(phase):
            row = snapshot(reader.fileno())
            rows.append(
                dict(
                    phase=phase,
                    same_gen=row["gen"] == old["gen"],
                    gen=row["gen"],
                    same_bytes=row["digest"] == old["digest"],
                    same_inode=row["inode"] == old["inode"],
                    restored_mtime=row["mtime"] == old["mtime"],
                )
            )

        take("initial")
        with p.open("r+b", buffering=0) as writer:
            take("write_handle_open")
            os.pwrite(writer.fileno(), b"Q", 3)
            os.utime(p, ns=(original.st_atime_ns, original.st_mtime_ns))
            take("pwrite_before_close")
            os.fsync(writer.fileno())
            take("pwrite_after_fsync")
        take("pwrite_closed")
        old = snapshot(reader.fileno())
        with p.open("r+b", buffering=0) as writer:
            with mmap.mmap(writer.fileno(), 0, access=mmap.ACCESS_WRITE) as m:
                take("mapped_before_edit")
                m[14] ^= 1
                os.utime(p, ns=(original.st_atime_ns, original.st_mtime_ns))
                take("mapped_after_edit")
                m.flush()
                take("mapped_flushed")
            take("unmapped_writer_open")
        take("unmapped_writer_closed")
        old = snapshot(reader.fileno())
        with mmap.mmap(reader.fileno(), 0, access=mmap.ACCESS_READ) as m:
            assert len(m) == len(initial)
            take("mapped_readonly")
        take("read_mapping_closed")
        os.chmod(p, 0o600)
        take("chmod")
        srcdata = src.read_bytes()
        assert srcdata != p.read_bytes() and srcdata == initial
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
        print(
            json.dumps(
                dict(platform=platform.platform(), rows=run(Path(tmp))), indent=2
            )
        )
