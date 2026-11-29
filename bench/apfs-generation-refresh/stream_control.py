"""Observe live APFS data stream identity on dirty and memory-mapped clones."""

import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct
import sys
import tempfile
from control import snapshot

lib = ctypes.CDLL(None, use_errno=True)
attrs = struct.pack("=HH5I", 5, 0, 0x80000000, 0, 0, 0, 0x100)


def stream(fd):
    buf = ctypes.create_string_buffer(64)
    if lib.fgetattrlist(fd, attrs, buf, len(buf), 0x20):
        raise OSError(ctypes.get_errno(), "fgetattrlist")
    words = struct.unpack_from("=6IQ", buf.raw)
    assert words[:6] == (32, 0x80000000, 0, 0, 0, 0x100)
    return words[6]


def measure(root):
    p = root / "target"
    ref = root / "sealed"
    original = hashlib.shake_256(b"reference").digest(131072)
    ref.write_bytes(original)
    rows = []
    with ref.open("rb", buffering=0) as seed:
        for case in (
            "pwrite",
            "rw_mapping",
            "zero",
            "truncate",
            "same_bytes",
            "atomic_replace",
        ):
            assert lib.clonefile(os.fsencode(ref), os.fsencode(p), 0) == 0
            with p.open("r+b", buffering=0) as f, p.open("rb", buffering=0) as reader:

                def sample(phase):
                    with p.open("rb", buffering=0) as path_fd:
                        now = snapshot(path_fd.fileno())
                        rows.append(
                            dict(
                                case=case,
                                phase=phase,
                                path_gen=now["gen"],
                                path_stream=stream(path_fd.fileno()),
                                reader_stream=stream(reader.fileno()),
                                seed_stream=stream(seed.fileno()),
                                same_bytes=now["digest"]
                                == hashlib.sha256(original).hexdigest(),
                            )
                        )

                sample("cloned")
                if case == "rw_mapping":
                    with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_WRITE) as m:
                        sample("mapped")
                        m[0] ^= 1
                        sample("mapped_changed")
                        m.flush()
                        sample("mapped_after_flush")
                    sample("unmapped")
                elif case == "atomic_replace":
                    other = root / "other"
                    other.write_bytes(b"X" * len(original))
                    other.replace(p)
                elif case == "truncate":
                    f.truncate(0)
                    f.truncate(len(original))
                else:
                    data = (
                        original
                        if case == "same_bytes"
                        else b"\0" * len(original)
                        if case == "zero"
                        else bytes([original[0] ^ 1])
                    )
                    os.pwrite(f.fileno(), data, 0)
                sample("writer_open")
                os.fsync(f.fileno())
                sample("synced")
            with p.open("rb") as reader:
                sample("closed")
            p.unlink()
        assert ref.read_bytes() == original
    return rows


with tempfile.TemporaryDirectory(dir=sys.argv[1]) as tmp:
    print(json.dumps(measure(Path(tmp)), indent=2))
