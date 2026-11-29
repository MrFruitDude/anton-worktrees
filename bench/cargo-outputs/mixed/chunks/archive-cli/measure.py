"""Qualify directory-mode capture against the recorded 1,480-file Cargo inventory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import tempfile
import time

INVENTORY_SHA256 = "77ff6817be274409d985f1372d412deef408e8f960b25eb5636422a833f99c97"


def source(path):
    return os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME | os.O_NOFOLLOW), "rb")


def identity(metadata):
    return (
        metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_size,
        metadata.st_atime_ns, metadata.st_mtime_ns, metadata.st_ctime_ns,
    )


def digest(path):
    with source(path) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(binary, *args):
    start = time.monotonic()
    output = subprocess.run((binary, *args), text=True, capture_output=True, check=True)
    return output.stdout, time.monotonic() - start


def qualify(args, temporary, inventory):
    executable = temporary / "anton-archive"
    shutil.copy2(args.binary, executable)
    version, _ = run(executable, "--version")
    groups = inventory["groups"]
    assert len(groups) == 12
    expected, original_identities = {}, {}
    roots = []
    stage_start = time.monotonic()
    for index, group in enumerate(groups):
        root = temporary / f"tree-{index:02}"
        root.mkdir()
        roots.append(root)
        for relative, record in group["files"].items():
            rel = Path(relative)
            assert not rel.is_absolute() and all(part != ".." for part in rel.parts)
            assert rel.parts[0] == "target"
            original = Path(group["root"]) / rel
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with source(original) as stream:
                metadata = os.fstat(stream.fileno())
                before = identity(metadata)
                assert stat.S_ISREG(metadata.st_mode) and metadata.st_size == record["bytes"]
                assert hashlib.file_digest(stream, "sha256").hexdigest() == record["sha256"]
                stream.seek(0)
                with target.open("xb") as output:
                    shutil.copyfileobj(stream, output, length=1 << 20)
                assert identity(os.fstat(stream.fileno())) == before
                assert identity(original.lstat()) == before
            assert target.stat().st_size == record["bytes"] and digest(target) == record["sha256"]
            assert (metadata.st_dev, metadata.st_ino) != (target.stat().st_dev, target.stat().st_ino)
            original_identities[original] = before, record["sha256"]
            expected[f"tree-{index:02}/{relative}"] = record["bytes"], record["sha256"]
    stage_seconds = time.monotonic() - stage_start
    assert len(expected) == len(original_identities) == 1480

    archive = temporary / "cargo.anton"
    packed, create_wall_seconds = run(executable, "create", archive, *roots)
    stats = json.loads(packed)
    listing, list_seconds = run(executable, "list", archive)
    checked, check_seconds = run(executable, "check", archive)
    check_stats = json.loads(checked)
    assert check_stats["files_verified"] == len(expected)
    actual = {}
    for line in listing.splitlines():
        row = json.loads(line)
        assert row["path"] not in actual
        actual[row["path"]] = row["bytes"], row["sha256"]
    assert actual == expected

    # This consumer checks an actual Rust archive independently of Anton's decoder.
    entry = max((path for path in expected if path.endswith(".rlib")),
                key=lambda path: expected[path][0])
    extracted = temporary / "consumer.rlib"
    _, extract_seconds = run(executable, "extract", archive, entry, extracted)
    assert (extracted.stat().st_size, digest(extracted)) == expected[entry]
    members = subprocess.run(
        ("ar", "t", extracted), text=True, capture_output=True, check=True,
    ).stdout.splitlines()
    assert any(member.endswith(".o") for member in members)

    protected_start = time.monotonic()
    for original, (before, expected_digest) in original_identities.items():
        assert identity(original.lstat()) == before and digest(original) == expected_digest
        assert identity(original.lstat()) == before
    protected_seconds = time.monotonic() - protected_start

    with source(archive) as stream:
        stream.seek(-24, os.SEEK_END)
        *_, dictionary_bytes, magic = struct.unpack("<QQ8s", stream.read(24))
    assert dictionary_bytes == 0 and magic == b"ANTLAB05"
    logical_bytes = sum(size for size, _ in expected.values())
    archive_bytes = archive.stat().st_size
    return {
        "state": "complete",
        "command": "anton-archive create NEW_ARCHIVE DIR ...",
        "inventory_sha256": INVENTORY_SHA256,
        "binary_version": version.strip(),
        "binary_sha256": digest(executable),
        "archive_sha256": digest(archive),
        "trees": len(roots),
        "files": len(expected),
        "logical_input_bytes": logical_bytes,
        "archive_bytes": archive_bytes,
        "logical_to_archive_ratio": logical_bytes / archive_bytes,
        "dictionary_bytes_from_trailer": dictionary_bytes,
        "create_wall_seconds": create_wall_seconds,
        "create_json": stats,
        "list_wall_seconds": list_seconds,
        "listed_paths_sizes_hashes_equal": len(actual),
        "check_wall_seconds": check_seconds,
        "check_json": check_stats,
        "extract_wall_seconds": extract_seconds,
        "extract_bytes": extracted.stat().st_size,
        "extract_hash_matches_inventory": True,
        "extract_gnu_ar_members": len(members),
        "extract_gnu_ar_object_members": sum(name.endswith(".o") for name in members),
        "staging_wall_seconds": stage_seconds,
        "source_readback_wall_seconds": protected_seconds,
        "source_paths_hash_and_stat_unchanged": len(original_identities),
        "kernel": os.uname().release,
        "stock_allocation_or_mount_timing": "NOT_RUN",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("inventory", "binary", "scratch", "result"):
        parser.add_argument(f"--{argument}", required=True, type=Path)
    args = parser.parse_args()
    assert not args.result.exists()
    with source(args.inventory) as stream:
        data = stream.read()
    assert hashlib.sha256(data).hexdigest() == INVENTORY_SHA256
    inventory = json.loads(data)
    with tempfile.TemporaryDirectory(prefix="archive-cli-", dir=args.scratch) as temporary:
        evidence = qualify(args, Path(temporary), inventory)
    with args.result.open("x") as output:
        json.dump(evidence, output, indent=2)
        output.write("\n")
    print(json.dumps(evidence))


if __name__ == "__main__":
    main()
