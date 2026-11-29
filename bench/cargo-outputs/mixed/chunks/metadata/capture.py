"""Capture metadata only for an owner/group-matched Cargo archive projection."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import struct

MAGIC = b"ANTMETA1"
HEADER = struct.Struct("<8sIIII32s")
CHECKSUM_BYTES = 32
RECORD = struct.Struct("<HQ")
MAX_NODES = 100_000
MAX_NSEC = (1 << 63) - 1


class Unsupported(Exception):
    pass


def lower(mode, root, relative, expected_size=None, digest=None):
    name = root / relative
    meta = name.lstat()
    if (meta.st_uid, meta.st_gid) != (os.geteuid(), os.getegid()):
        raise Unsupported("other_owner_or_group")
    if stat.S_ISLNK(meta.st_mode):
        raise Unsupported("symlink")
    if mode == "directory":
        if not stat.S_ISDIR(meta.st_mode):
            raise Unsupported("not_directory")
    else:
        if not stat.S_ISREG(meta.st_mode):
            raise Unsupported("not_regular")
        if meta.st_nlink != 1:
            raise Unsupported("hard_link")
        if meta.st_size != expected_size:
            raise Unsupported("size_mismatch")
    if meta.st_mode & 0o7000:
        raise Unsupported("special_mode")
    if not 0 <= meta.st_mtime_ns <= MAX_NSEC:
        raise Unsupported("mtime_outside_bound")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_NONBLOCK
    if mode == "directory":
        flags |= os.O_DIRECTORY
    fd = os.open(name, flags)
    try:
        def signature(s):
            return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_gid,s.st_size,
                    s.st_nlink,s.st_mtime_ns,s.st_ctime_ns)
        if signature(os.fstat(fd)) != signature(meta):
            raise Unsupported("changed_input")
        if os.listxattr(fd):
            raise Unsupported("acl_or_xattr")
        if digest is not None:
            with os.fdopen(os.dup(fd),"rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest() != digest:
                    raise Unsupported("content_mismatch")
        if signature(os.fstat(fd)) != signature(meta):
            raise Unsupported("changed_input")
    finally:
        os.close(fd)
    return stat.S_IMODE(meta.st_mode), meta.st_mtime_ns


def capture(inventory, verify_content=False):
    dirs, files = {}, {}
    failures = Counter()
    wanted_dirs = set()
    wanted_files = set()
    for ordinal, group in enumerate(inventory["groups"]):
        root = Path(group["root"])
        prefix = PurePosixPath(f"tree-{ordinal:02}")
        verified_dirs = set()
        for relative, spec in sorted(group["files"].items()):
            parts = relative.split("/")
            if any(part in ("", ".", "..") for part in parts):
                raise Unsupported("unsafe_inventory_path")
            if not (len(parts) == 4 and parts[0] == "target" and
                    parts[1] in ("debug", "release") and parts[2] == "deps" or
                    len(parts) == 7 and parts[0] == "target" and
                    parts[1] in ("debug", "release") and parts[2] == "build" and parts[5] == "out"):
                raise Unsupported("path_outside_cargo_layout")
            rel = PurePosixPath(relative)
            if rel.suffix not in (".rlib", ".rmeta") or not 64 << 10 <= spec["bytes"] <= 256 << 20:
                raise Unsupported("outside_artifact_policy")
            virtual_path = str(prefix / rel)
            if virtual_path in wanted_files:
                raise Unsupported("duplicate_inventory_path")
            wanted_files.add(virtual_path)
            parents = tuple(reversed(rel.parents))
            wanted_dirs.update(str(prefix / parent) for parent in parents)
            try:
                # Check ancestors before the file so symlink paths never resolve to payloads.
                for parent in parents:
                    if parent not in verified_dirs:
                        dirs[str(prefix / parent)] = lower("directory", root, parent)
                        verified_dirs.add(parent)
                files[virtual_path] = lower("regular", root, rel, spec["bytes"],
                                           spec["sha256"] if verify_content else None)
            except Unsupported as error:
                failures[str(error)] += 1
            except OSError:
                failures["cannot_stat_or_list_xattr"] += 1
    assert len(wanted_dirs) + len(wanted_files) <= MAX_NODES
    assert not set(dirs).intersection(files)
    return dirs, files, dict(wanted_files=len(wanted_files), captured_files=len(files),
                             wanted_directories=len(wanted_dirs), captured_directories=len(dirs),
                             rejected_file_paths=dict(failures))


def bind_archive(archive, inventory):
    expected = {f"tree-{ordinal:02}/{rel}": (spec["bytes"], spec["sha256"])
                for ordinal, group in enumerate(inventory["groups"])
                for rel, spec in group["files"].items()}
    with archive.open("rb") as stream:
        archive_hash = hashlib.file_digest(stream, "sha256").digest()
        stream.seek(-24, os.SEEK_END)
        pos, _dict, magic = struct.unpack("<QQ8s", stream.read(24))
        index_size = stream.tell() - 24 - pos
        if magic not in (b"ANTLAB03", b"ANTLAB05") or not 0 < index_size < 256 << 20:
            raise Unsupported("invalid_archive_index")
        stream.seek(pos)
        items = json.loads(stream.read(index_size))["items"]
    actual = {item["path"]: (item["bytes"],item["sha256"]) for item in items}
    if len(actual) != len(items) or actual != expected:
        raise Unsupported("archive_does_not_match_inventory")
    return archive_hash


def emit(sidecar, archive_hash, dirs, files):
    payload = bytearray(HEADER.pack(
        MAGIC, len(dirs), len(files), os.geteuid(), os.getegid(), archive_hash))
    for entries in (dirs,files):
        for _, values in sorted(entries.items()):
            payload.extend(RECORD.pack(*values))
    with sidecar.open("xb") as stream:
        stream.write(payload)
        stream.write(hashlib.sha256(payload).digest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--sidecar", type=Path)
    parser.add_argument("--summary", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.archive) != bool(args.sidecar):
        parser.error("--archive and --sidecar must be supplied together")
    inventory = json.loads(args.inventory.read_text())
    dirs, files, summary = capture(inventory, verify_content=bool(args.archive))
    summary["complete"] = (summary["captured_files"] == summary["wanted_files"] and
                           summary["captured_directories"] == summary["wanted_directories"])
    summary["bytes"] = HEADER.size + RECORD.size*(len(files)+len(dirs)) + CHECKSUM_BYTES
    if args.archive:
        if not summary["complete"]:
            raise Unsupported(f"metadata capture rejected: {summary['rejected_file_paths']}")
        emit(args.sidecar, bind_archive(args.archive, inventory), dirs, files)
        assert args.sidecar.stat().st_size == summary["bytes"]
    args.summary.write_text(json.dumps(summary,indent=2)+"\n")
    print(summary,flush=True)


if __name__=="__main__":
    main()
