#!/usr/bin/env python3
"""Compare existing provenance attributes on native Git files and APFS clones."""
import argparse
from collections import Counter
import ctypes
import errno
import json
import os
from pathlib import Path
import subprocess
import tempfile

from eligibility import classify, libc, xattr_names, XATTR_SHOWCOMPRESSION

PROVENANCE = b"com.apple.provenance"
libc.fclonefileat.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int)
libc.fclonefileat.restype = ctypes.c_int


def provenance(path):
    names = xattr_names(path)
    if os.fsdecode(PROVENANCE) not in names:
        return False, None, any(names)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        size = libc.fgetxattr(fd, PROVENANCE, None, 0, 0, XATTR_SHOWCOMPRESSION)
        if not 0 <= size <= 65536:
            return True, None, len(names) > 1
        payload = ctypes.create_string_buffer(max(size, 1))
        actual = libc.fgetxattr(fd, PROVENANCE, payload, size, 0, XATTR_SHOWCOMPRESSION)
        return True, payload.raw[:size] if size == actual else None, len(names) > 1
    finally:
        os.close(fd)


def run(fixture, root):
    source, oracle, clone = (root / label for label in ("source", "oracle", "clone"))
    home = root / "home"
    for folder in (oracle, clone, home):
        folder.mkdir()
    git = "/opt/homebrew/bin/git"
    env = dict(HOME=str(home), PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
               LANG="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def command(*args, **kwargs):
        return subprocess.check_output([git, *args], timeout=45, **kwargs)

    command("clone", "--quiet", "--no-local", fixture, source, env=env)
    rows = command("-C", source, "ls-tree", "-rz", "HEAD", env=env)
    paths = []
    for entry in rows.rstrip(b"\0").split(b"\0"):
        metadata, name = entry.split(b"\t", 1)
        if not metadata.startswith((b"100644 blob ", b"100755 blob ")):
            continue
        relative = os.fsdecode(name)
        if classify(source / relative) in ("eligible_source", "xattrs"):
            paths.append(relative)
        if len(paths) == 64:
            break
    assert len(paths) == 64
    private_env = dict(env, GIT_INDEX_FILE=str(root / "oracle.index"), GIT_WORK_TREE=str(oracle))
    command("-C", source, "read-tree", "HEAD", env=private_env)
    command("-C", source, "checkout-index", "--", *paths, env=private_env)
    fields = ("source", "oracle", "clone")
    counts = {label: Counter(present=0, readable=0, other_xattrs=0) for label in fields}
    clone_dir = os.open(clone, os.O_RDONLY | os.O_DIRECTORY)
    compared = all_equal = differences = missing_or_unreadable = 0
    try:
        for index, name in enumerate(paths):
            cloned_name = str(index)
            donor = os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                if libc.fclonefileat(donor, clone_dir, os.fsencode(cloned_name), 3):
                    raise OSError(ctypes.get_errno(), "fclonefileat")
            finally:
                os.close(donor)
            values = []
            for label, path in zip(fields, (source / name, oracle / name, clone / cloned_name)):
                present, value, other = provenance(path)
                counts[label].update(present=int(present), readable=int(value is not None),
                                     other_xattrs=int(other))
                values.append(value)
            compared += 1
            if None in values:
                missing_or_unreadable += 1
                break
            if values[0] != values[1] or values[0] != values[2]:
                differences += 1
                break
            all_equal += 1
    finally:
        os.close(clone_dir)
    return {"git": command("--version", env=env).decode().strip(),
            "requested_comparisons": 64, "compared": compared, "all_three_equal": all_equal,
            "unequal": differences, "missing_or_unreadable": missing_or_unreadable, "files": counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="provenance-") as temp:
        print(json.dumps(run(args.fixture.resolve(), Path(temp).resolve()), indent=2))


if __name__ == "__main__":
    main()
