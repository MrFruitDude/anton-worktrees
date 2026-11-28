#!/usr/bin/env python3
"""Inventory the clean source donor before error-prone clone and oracle checks."""
import argparse
from collections import Counter
import ctypes
import errno
import json
import os
from pathlib import Path
import stat
import subprocess


libc = ctypes.CDLL(None, use_errno=True)
libc.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_int)
libc.acl_get_fd_np.restype = ctypes.c_void_p
libc.acl_free.argtypes = (ctypes.c_void_p,)
libc.flistxattr.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
libc.flistxattr.restype = ctypes.c_ssize_t
libc.fgetxattr.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                          ctypes.c_uint32, ctypes.c_int)
libc.fgetxattr.restype = ctypes.c_ssize_t
XATTR_SHOWCOMPRESSION = 0x0020
libc.listxattr.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
libc.listxattr.restype = ctypes.c_ssize_t


def no_acl(fd):
    acl = libc.acl_get_fd_np(fd, 0x100)
    if acl:
        libc.acl_free(acl)
        return False
    return ctypes.get_errno() == errno.ENOENT


def no_xattrs(fd):
    if libc.flistxattr(fd, None, 0, XATTR_SHOWCOMPRESSION) != 0:
        return False
    return all(libc.fgetxattr(fd, name, None, 0, 0, XATTR_SHOWCOMPRESSION) == -1
               and ctypes.get_errno() == errno.ENOATTR
               for name in (b"com.apple.decmpfs", b"com.apple.ResourceFork"))


def classify(path):
    listed = path.lstat()
    if not stat.S_ISREG(listed.st_mode):
        return "not_regular"
    if listed.st_uid != os.geteuid() or listed.st_gid != os.getegid():
        return "ownership"
    if listed.st_nlink != 1:
        return "hardlink"
    if listed.st_flags:
        return f"flags_{listed.st_flags:#x}"
    if listed.st_mode & 0o7022:
        return "permissions"
    if listed.st_size < 4096:
        return "below_minimum"
    if listed.st_size > 16 << 20:
        return "above_maximum"
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if not no_xattrs(fd):
            return "xattrs"
        if not no_acl(fd):
            return "acl"
        try:
            if os.lseek(fd, 0, os.SEEK_DATA) != 0 or os.lseek(fd, 0, os.SEEK_HOLE) != listed.st_size:
                return "sparse"
        except OSError as error:
            return f"extent_error_{error.errno}"
        return "eligible_source"
    finally:
        os.close(fd)


def xattr_names(path):
    payload = ctypes.create_string_buffer(65536)
    length = libc.listxattr(os.fsencode(path), payload, len(payload), XATTR_SHOWCOMPRESSION)
    if length < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), str(path))
    return [os.fsdecode(name) for name in payload.raw[:length].split(b"\0") if name]


def inventory(repo, paths):
    by_reason = {}
    xattrs = Counter()
    for name in paths:
        path = repo / os.fsdecode(name)
        info = path.lstat()
        reason = classify(path)
        count = by_reason.setdefault(reason, Counter())
        count.update(files=1, logical_bytes=info.st_size, allocated_bytes=info.st_blocks * 512)
        if reason == "xattrs":
            xattrs.update(xattr_names(path))
    return {"counts": by_reason, "xattr_names_for_exclusions": xattrs,
            "minimum_bytes": 4096, "maximum_bytes": 16 << 20,
            "scope": "source file checks before directory, oracle and private clone validation"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("--git", default="/opt/homebrew/bin/git")
    args = parser.parse_args()
    tree = subprocess.check_output([args.git, "-C", args.repo, "ls-tree", "-rz", "HEAD"])
    paths = [row.split(b"\t", 1)[1] for row in tree.rstrip(b"\0").split(b"\0")]
    print(json.dumps(inventory(args.repo, paths), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
