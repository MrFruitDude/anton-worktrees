"""Verify multi-block encoding, normal reads and ordinary edits on a disposable APFS volume."""

import argparse, ctypes, json, os, random, stat, tempfile
from pathlib import Path
from device_io import apfs

p = argparse.ArgumentParser(description=__doc__)
for n in ("library", "scratch", "output"):
    p.add_argument("--" + n, type=Path, required=True)
a = p.parse_args()
fn = ctypes.CDLL(str(a.library)).anton_write_meta
fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32]
fn.restype = ctypes.c_int
cases = []
with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
    with apfs(Path(folder), owners=True) as (mount, _, _):
        for size in (16384, 65535, 65536, 65537, 131072, 1048576):
            path = mount / str(size)
            block = random.Random(size).randbytes(8192)
            data = bytearray((block * ((size + 8191) // 8192))[:size])
            for i in range(65536, size, 65536):
                data[i - 1 : i + 1] = b"AZ"
            data = bytes(data)
            assert fn(os.fsencode(path), data, size, 0o600) == 0
            assert path.read_bytes() == data and path.stat().st_flags & 32
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            with path.open("r+b") as f:
                f.seek(size // 2)
                f.write(b"NATIVE")
            assert (
                path.read_bytes()
                == data[: size // 2] + b"NATIVE" + data[size // 2 + 6 :]
            )
            cases.append(dict(size=size, contents=True, mode=True, edit=True))
        for name, data in (
            ("short", b"a" * 123),
            ("over", b"a" * (1048576 + 1)),
            ("noise", random.Random(67).randbytes(131072)),
        ):
            path = mount / name
            assert (
                fn(os.fsencode(path), data, len(data), 0o600) != 0 and not path.exists()
            )
            cases.append(dict(control=name, declined=True))
        orig = mount / "occupied"
        orig.write_bytes(b"keep")
        alias = mount / "symlink"
        alias.symlink_to(orig)
        for path in (orig, alias):
            data = b"a" * 65536
            assert (
                fn(os.fsencode(path), data, len(data), 0o600) != 0
                and orig.read_bytes() == b"keep"
            )
            cases.append(dict(control=path.name, declined=True))
        assert alias.is_symlink()
a.output.write_text(json.dumps(cases, indent=2) + "\n")
