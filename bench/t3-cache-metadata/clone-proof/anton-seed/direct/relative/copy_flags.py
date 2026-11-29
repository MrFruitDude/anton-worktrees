"""Test whether Apple copy operations share a sealed file while supplying fresh metadata."""

import ctypes as ct
import hashlib
import json
import os
import platform
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

lib = ct.CDLL(None, use_errno=True)
ptr = ct.c_void_p
name = ct.c_char_p
integer = ct.c_int
flags = ct.c_uint32


def bind(func, restype, *args):
    entry = getattr(lib, func)
    entry.argtypes, entry.restype = args, restype
    return entry


alloc = bind("copyfile_state_alloc", ptr)
release = bind("copyfile_state_free", integer, ptr)
state_get = bind("copyfile_state_get", integer, ptr, flags, ptr)
clone = bind("clonefile", integer, name, name, flags)
copy = bind("copyfile", integer, name, name, ptr, flags)
fcopy = bind("fcopyfile", integer, integer, integer, ptr, flags)
getattrlist = bind("getattrlist", integer, name, ptr, ptr, ct.c_size_t, flags)
DATA, CLONE, FORCE = 8, 1 << 24, 1 << 25


def check(result):
    if result:
        code = ct.get_errno()
        raise OSError(code, os.strerror(code))


def attrs(path):
    request = struct.pack("=HH5I", 5, 0, 0x80000000, 0, 0, 0, 0x1108)
    result = ct.create_string_buffer(128)
    check(getattrlist(os.fsencode(path), request, result, len(result), 0x20))
    length, _, _, _, _, bitmap, private, clone_id, refs = struct.unpack_from(
        "=IIIIIIqQI", result.raw
    )
    assert length == 44 and bitmap == 0x1108 and clone_id
    s = path.stat()
    return {
        "clone_id": clone_id,
        "private_bytes": private,
        "refs": refs,
        "mode": stat.S_IMODE(s.st_mode),
        "immutable": bool(s.st_flags & stat.UF_IMMUTABLE),
        "birth": s.st_birthtime,
        "mtime_ns": s.st_mtime_ns,
        "atime_ns": s.st_atime_ns,
    }


def main():
    rows = []
    with tempfile.TemporaryDirectory(
        dir="/private/tmp", prefix="anton-copy-flags-"
    ) as tmp:
        base = Path(tmp)
        seed = base / "seed"
        seed.mkdir()
        source = seed / "data"
        payload = hashlib.shake_256(b"Anton APFS copyfile probe").digest(128 * 1024)
        source.write_bytes(payload)
        source.chmod(0o755)
        os.utime(source, (1200000000, 1200000000))
        os.chflags(source, stat.UF_IMMUTABLE)
        os.chflags(seed, stat.UF_IMMUTABLE)
        try:
            # Separate the original birth time from every new file.
            time.sleep(1.05)
            for label, api, option in [
                ("directory-clone", "clonefile", 3),
                ("copy-data", "copyfile", DATA),
                ("copy-clone", "copyfile", DATA | CLONE),
                ("copy-force", "copyfile", DATA | FORCE),
                ("fd-data", "fcopyfile", DATA),
                ("fd-clone", "fcopyfile", DATA | CLONE),
                ("fd-force", "fcopyfile", DATA | FORCE),
            ]:
                to = base / label
                target = to / "data" if api == "clonefile" else to
                state = alloc()
                assert state
                try:
                    start = time.time_ns()
                    if api == "clonefile":
                        ret = clone(os.fsencode(seed), os.fsencode(to), option)
                    elif api == "copyfile":
                        ret = copy(os.fsencode(source), os.fsencode(to), state, option)
                    else:
                        with source.open("rb") as src, to.open("xb") as dst:
                            ret = fcopy(src.fileno(), dst.fileno(), state, option)
                    errno = ct.get_errno() if ret else 0
                    end = time.time_ns()
                    row = {"route": label, "errno": errno}
                    if ret == 0:
                        shared = ct.c_bool()
                        check(state_get(state, 10, ct.byref(shared)))
                        original, result = attrs(source), attrs(target)
                        assert target.read_bytes() == payload
                        row.update(
                            exact_bytes=True,
                            shared_id=original["clone_id"] == result["clone_id"],
                            mutable=not result["immutable"],
                            mode_matches=result["mode"] == original["mode"],
                            fresh_birth=start / 1e9 <= result["birth"] <= end / 1e9,
                            fresh_mtime=start <= result["mtime_ns"] <= end,
                            fresh_atime=start <= result["atime_ns"] <= end,
                            copyfile_reports_clone=shared.value
                            if api != "clonefile"
                            else None,
                            source=original,
                            destination=result,
                        )
                    rows.append(row)
                finally:
                    check(release(state))
                    if to.exists():
                        os.chflags(to, 0)
                    if target.exists():
                        os.chflags(target, 0)
            assert any(r.get("shared_id") for r in rows)
            assert any(r.get("fresh_birth") and r.get("mutable") for r in rows)
            assert source.read_bytes() == payload and attrs(source)["immutable"]
        finally:
            os.chflags(seed, 0)
            os.chflags(source, 0)
    Path(sys.argv[1]).write_text(
        json.dumps(
            {"status": "COMPLETE", "macos": platform.mac_ver()[0], "rows": rows},
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
