"""Verify APFS single-chunk resource-fork output and native Git reads."""
import argparse
import ctypes
import hashlib
import os
from pathlib import Path
import stat
import struct
import subprocess
import zlib

RECORD = struct.Struct("<20s32sIIHH")
FORK_HEAD = 260
FOOTER = bytes([
    0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,
    0x1c,0,0x32,0,0,ord('c'),ord('m'),ord('p'),ord('f'),0,0,0,0x0a,0,1,0xff,0xff,
    0,0,0,0,0,0,0,0,
])
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.getxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                          ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int]
LIBC.getxattr.restype = ctypes.c_ssize_t


def getxattr(path, name):
    raw_path = os.fsencode(path)
    raw_name = name.encode()
    # XATTR_SHOWCOMPRESSION is required to expose Apple's decmpfs/resource-fork attrs.
    size = LIBC.getxattr(raw_path, raw_name, None, 0, 0, 0x20)
    if size < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), str(path))
    buf = ctypes.create_string_buffer(size)
    got = LIBC.getxattr(raw_path, raw_name, buf, size, 0, 0x20)
    if got != size:
        raise OSError(ctypes.get_errno(), "xattr changed during read", str(path))
    return buf.raw


def records(bundle):
    raw = bundle.read_bytes()
    pos = 0
    out = []
    while pos < len(raw):
        oid, digest, logical, packed_len, path_len, mode = RECORD.unpack_from(raw, pos)
        pos += RECORD.size
        path = raw[pos:pos + path_len].decode("utf-8")
        pos += path_len
        packed = raw[pos:pos + packed_len]
        pos += packed_len
        out.append((oid.hex(), digest.hex(), logical, mode, path, packed))
    assert pos == len(raw)
    return out


def cmd(*args, env=None):
    return subprocess.run(args, check=True, text=True, capture_output=True, env=env).stdout.strip()


def verify(bundle, tree, root):
    entries = records(bundle)
    assert len(entries) == 354
    checked = []
    for oid, digest, logical, mode, rel, packed in entries:
        path = tree / rel
        info = path.stat()
        assert stat.S_ISREG(info.st_mode) and info.st_size == logical
        assert stat.S_IMODE(info.st_mode) == mode
        assert info.st_flags & 0x20, (rel, info.st_flags)
        data = path.read_bytes()
        assert len(data) == logical and hashlib.sha256(data).hexdigest() == digest
        assert hashlib.sha1(f"blob {logical}\0".encode() + data).hexdigest() == oid
        decmpfs = getxattr(path, "com.apple.decmpfs")
        assert decmpfs[:4] == b"fpmc" and struct.unpack_from("<I", decmpfs, 4)[0] == 4
        assert struct.unpack_from("<Q", decmpfs, 8)[0] == logical and len(decmpfs) == 16
        fork = getxattr(path, "com.apple.ResourceFork")
        compressed_at = FORK_HEAD + 12
        assert struct.unpack_from(">I", fork, 0)[0] == 0x100
        assert struct.unpack_from("<I", fork, FORK_HEAD)[0] == 1
        assert struct.unpack_from("<II", fork, FORK_HEAD + 4) == (12, len(packed))
        assert fork[compressed_at:compressed_at + len(packed)] == packed
        assert fork[-len(FOOTER):] == FOOTER
        assert zlib.decompress(packed) == data
        checked.append((oid, digest, logical, mode, rel, packed))

    # Copy-on-write clone readback and write isolation.
    source = tree / checked[len(checked) // 2][4]
    clone = root / "clone-probe"
    libc = ctypes.CDLL(None, use_errno=True)
    libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    rc = libc.clonefile(os.fsencode(source), os.fsencode(clone), 0)
    assert rc == 0, ctypes.get_errno()
    expected = source.read_bytes()
    assert clone.read_bytes() == expected and clone.stat().st_ino != source.stat().st_ino
    with clone.open("r+b") as f:
        f.write(bytes([expected[0] ^ 1]))
    assert clone.read_bytes() == bytes([expected[0] ^ 1]) + expected[1:]
    assert source.read_bytes() == expected
    clone.unlink()

    # A stock Git add, commit, linked worktree checkout and clean status consume
    # all compressed source files using normal file reads.
    repo = tree
    git_env = {
        "HOME": str(root), "PATH": "/usr/bin:/bin", "LANG": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }
    cmd("/usr/bin/git", "init", "-q", "-b", "main", repo, env=git_env)
    cmd("/usr/bin/git", "-C", repo, "add", ".", env=git_env)
    cmd("/usr/bin/git", "-C", repo, "commit", "-q", "-m", "resource fork read test", env=git_env)
    checkout = tree.parent / "git-worktree"
    cmd("/usr/bin/git", "-C", repo, "worktree", "add", "-q", "--detach", checkout, "HEAD", env=git_env)
    assert cmd("/usr/bin/git", "-C", checkout, "status", "--porcelain=v1", env=git_env) == ""
    for oid, digest, logical, mode, rel, _packed in checked:
        path = checkout / rel
        data = path.read_bytes()
        assert len(data) == logical and hashlib.sha256(data).hexdigest() == digest
        assert hashlib.sha1(f"blob {logical}\0".encode() + data).hexdigest() == oid
        assert stat.S_IMODE(path.stat().st_mode) == mode

    return {
        "verified_resource_fork_files": len(checked),
        "all_exact_original_zlib_streams_in_fork": True,
        "all_readback_hashes_and_modes_match": True,
        "copy_on_write_clone_edit_isolated": True,
        "stock_git_add_commit_linked_worktree_clean": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    args = parser.parse_args()
    args.bundle = args.bundle.resolve(strict=True)
    args.tree = args.tree.resolve(strict=True)
    args.scratch = args.scratch.resolve(strict=True)
    import json
    print(json.dumps(verify(args.bundle, args.tree, args.scratch), indent=2))
