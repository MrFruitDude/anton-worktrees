import argparse
import ctypes
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile

p = argparse.ArgumentParser()
for n in ("library", "fixture", "scratch", "out"):
    p.add_argument(n, type=Path)
a = p.parse_args()
lib = ctypes.CDLL(str(a.library))
fn = lib.anton_git_stats
fn.argtypes = [
    ctypes.c_char_p,
    ctypes.c_char_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
]
fn.restype = ctypes.c_int


def collect(root, names, eligible=True):
    data = b"\x00".join(names)
    out = ctypes.create_string_buffer(40 * len(names))
    result = fn(os.fsencode(root), data, len(data), out, len(out))
    if not eligible:
        assert result != 0, names
        return "fallback"
    assert result == 0, f"bulk collection returned {result}, {len(names)} paths"
    for i, n in enumerate(names):
        st = os.lstat(os.fsencode(root) + b"/" + n)
        expected = (
            *divmod(st.st_ctime_ns, 10**9),
            *divmod(st.st_mtime_ns, 10**9),
            st.st_dev,
            st.st_ino,
            st.st_uid,
            st.st_gid,
            st.st_size,
            st.st_mode,
        )
        vals = struct.unpack_from("<10I", out, i * 40)
        assert vals == tuple(x & 0xFFFFFFFF for x in expected), (n, vals, expected)
    return len(names)


names = (
    subprocess.check_output(
        ["/opt/homebrew/bin/git", "-C", a.fixture, "ls-files", "-z"]
    )
    .rstrip(b"\0")
    .split(b"\0")
)
with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
    d = Path(folder)
    (d / "nested").mkdir()
    (d / "nested/name\nline").write_bytes(b"1")
    (d / "empty").touch()
    (d / "mode").write_bytes(b"2")
    (d / "mode").chmod(0o755)
    (d / "link").symlink_to("mode")
    (d / "café").touch()
    outcomes = dict(
        regular=collect(d, [b"nested/name\nline", b"empty", b"mode"]),
        link=collect(d, [b"link"], False),
        directory=collect(d, [b"nested"], False),
        missing=collect(d, [b"absent"], False),
        folded=collect(d, [b"MODE"], False),
        duplicate=collect(d, [b"mode", b"mode"], False),
        nonfile_parent=collect(d, [b"empty/a"], False),
    )
    outcomes["fixture"] = collect(a.fixture, names)
    a.out.write_text(json.dumps(outcomes, indent=2) + "\n")
