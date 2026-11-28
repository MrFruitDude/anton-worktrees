#!/usr/bin/env python3
"""Measure retained APFS bytes before and after Anton-style metadata updates."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import stat
import struct
import subprocess
import tempfile
import time

LIBC = ctypes.CDLL(None, use_errno=True)
UF_IMMUTABLE = 2
ATTRIBUTES = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x1108)
STAMP_ATTRIBUTES = struct.pack("=HHIIIII", 5, 0, 0x00041600, 0, 0, 0, 0)
FIXTURE_TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FIXTURE_MANIFEST = "07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863"
CLONES = 10


def run(*args):
    return subprocess.check_output(args, timeout=60)


def checked(result, path):
    if result != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(path))


def stream(path):
    buf = ctypes.create_string_buffer(128)
    checked(LIBC.getattrlist(os.fsencode(path), ATTRIBUTES, buf, len(buf), 0x20), path)
    size, _, _, _, _, bitmap, private, clone, refs = struct.unpack_from("=IIIIIIqQI", buf.raw)
    assert size == 44 and bitmap == 0x1108 and clone > 0, path
    return private, clone, refs


def detach(image):
    for _ in range(10):
        images = plistlib.loads(run("/usr/bin/hdiutil", "info", "-plist"))["images"]
        matches = [row for row in images if Path(row["image-path"]).resolve() == image]
        if not matches:
            return
        device = matches[0]["system-entities"][0]["dev-entry"]
        response = subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", device],
                                  capture_output=True, timeout=20)
        if not response.returncode:
            return
        time.sleep(0.25)
    response.check_returncode()


def settle(image, mount):
    run("/bin/sync")
    detach(image)
    run("/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", "-owners", "on",
        "-mountpoint", mount, image)
    info = plistlib.loads(run("/usr/sbin/diskutil", "info", "-plist", mount))
    reference = info["APFSContainerReference"]
    apfs = plistlib.loads(run("/usr/sbin/diskutil", "apfs", "list", "-plist", reference))
    container, = [item for item in apfs["Containers"] if item["ContainerReference"] == reference]
    mounted = run("/sbin/mount").decode().splitlines()
    line, = [line for line in mounted if f" on {mount} (" in line]
    assert "noowners" not in line, line
    return {"mount": line, "capacity_bytes": container["CapacityCeiling"],
            "free_bytes": container["CapacityFree"],
            "occupied_bytes": container["CapacityCeiling"] - container["CapacityFree"]}


def inspect(root, names, dirs, *, sealed, timestamp=None, payload=True):
    content, permissions, clone_ids, references = (hashlib.sha256() for _ in range(4))
    logical = allocated = private_bytes = 0
    ids = []
    sec, ns = divmod(timestamp or 0, 1_000_000_000)
    for name in [*dirs, *names]:
        path = root / os.fsdecode(name)
        st = path.lstat()
        assert bool(st.st_flags & UF_IMMUTABLE) == sealed, path
        if timestamp is not None:
            assert abs(st.st_birthtime - (sec + ns / 1e9)) < 1e-6, path
            assert st.st_mtime_ns == st.st_atime_ns == timestamp, path
    for name in names:
        path = root / os.fsdecode(name)
        st = path.lstat()
        assert stat.S_ISREG(st.st_mode), path
        mode = stat.S_IMODE(st.st_mode)
        permissions.update(name + b"\0" + mode.to_bytes(2, "big"))
        if payload:
            data = path.read_bytes()
            assert len(data) == st.st_size, path
            prefix = b"100755 " if mode & 0o111 else b"100644 "
            content.update(prefix + name + b"\0" + hashlib.sha256(data).digest())
        private, clone, refs = stream(path)
        private_bytes += private
        ids.append(clone)
        clone_ids.update(struct.pack("=Q", clone))
        references.update(struct.pack("=I", refs))
        logical += st.st_size
        allocated += st.st_blocks * 512
    assert (len(names), logical) == (6001, 114354961)
    if payload:
        assert content.hexdigest() == FIXTURE_MANIFEST, root
    return {
        "regular_files": len(names), "directories": len(dirs), "logical_bytes": logical,
        "allocated_file_bytes": allocated, "private_stream_bytes": private_bytes,
        "permission_sha256": permissions.hexdigest(),
        "content_sha256": content.hexdigest() if payload else None,
        "clone_id_sha256": clone_ids.hexdigest(), "refcount_sha256": references.hexdigest(),
        "all_6001_metadata_verified": True, "sealed": sealed, "stamp_ns": timestamp,
    }, ids


def stamp(root, names, dirs):
    now = time.time_ns()
    date = struct.pack("=qq", *divmod(now, 1_000_000_000))
    for name in [*names, *dirs]:
        path = root / os.fsdecode(name)
        previous_flags = path.lstat().st_flags
        assert previous_flags & UF_IMMUTABLE, path
        packed = 3 * date + struct.pack("=I", previous_flags & ~UF_IMMUTABLE)
        checked(LIBC.setattrlist(os.fsencode(path), STAMP_ATTRIBUTES, packed, len(packed), 1),
                path)
    return now


def protocol(fixture, output, mode):
    result = {"status": "started", "os": run("/usr/bin/sw_vers").decode().splitlines(),
              "machine": platform.machine(), "fixture": str(fixture), "clone_count": CLONES,
              "protocol": mode}
    assert result["machine"] == "arm64"
    base = Path(tempfile.mkdtemp(prefix="anton-metadata.", dir="/private/tmp")).resolve()
    image, mount = base / "probe.sparseimage", base / "mount"
    mount.mkdir()
    start = time.monotonic()

    def save():
        result["elapsed_seconds"] = time.monotonic() - start
        output.write_text(json.dumps(result, indent=2) + "\n")

    def measure(label):
        gauge = settle(image, mount)
        result["measurements"][label] = gauge
        save()
        print(label, gauge["occupied_bytes"], flush=True)

    result["measurements"] = {}
    try:
        run("/usr/bin/hdiutil", "create", "-quiet", "-size", "2g", "-fs", "APFS", "-type",
            "SPARSE", "-volname", "AntonMetadataProbe", image)
        measure("empty")
        (mount / ".metadata_never_index").touch()
        (mount / ".fseventsd").mkdir(exist_ok=True)
        (mount / ".fseventsd/no_log").touch()
        source = mount / "seed"
        run("/usr/bin/git", "clone", "--quiet", "--no-local", fixture, source)
        assert run("/usr/bin/git", "-C", source, "rev-parse", "HEAD^{tree}").decode().strip() == FIXTURE_TREE
        result["fixture_tree"] = FIXTURE_TREE
        names = sorted(run("/usr/bin/git", "-C", source, "ls-files", "-z").split(b"\0")[:-1])
        shutil.rmtree(source / ".git")
        all_paths = list(source.rglob("*"))
        assert sorted(os.fsencode(p.relative_to(source)) for p in all_paths if p.is_file()) == names
        dirs = sorted((os.fsencode(p.relative_to(source)) for p in all_paths if p.is_dir()),
                      key=lambda name: (-name.count(b"/"), name))
        dirs.append(b"")
        sealed = mode != "fresh-unsealed"
        if sealed:
            for name in [*names, *dirs]:
                path = source / os.fsdecode(name)
                os.chflags(path, path.lstat().st_flags | UF_IMMUTABLE)
        result["seed"], seed_ids = inspect(source, names, dirs, sealed=sealed)
        measure("sealed_seed" if sealed else "unsealed_seed")
        trees = [mount / f"clone-{i:02}" for i in range(CLONES)]
        stamps = []
        for tree in trees:
            checked(LIBC.clonefile(os.fsencode(source), os.fsencode(tree), 3), tree)
            if mode == "fresh-immediate":
                stamps.append(stamp(tree, names, dirs))
        if mode != "staged":
            measure("clones")
            measure("clones_noop_remount")
            result["after"] = []
            for i, tree in enumerate(trees):
                timestamp = stamps[i] if stamps else None
                row, ids = inspect(tree, names, dirs, sealed=False, timestamp=timestamp)
                row["matching_seed_clone_ids"] = sum(a == b for a, b in zip(ids, seed_ids))
                assert row["matching_seed_clone_ids"] == len(names)
                assert row["permission_sha256"] == result["seed"]["permission_sha256"], tree
                result["after"].append(row)
            measure("clones_after_readback")
            result["status"] = "verified"
            return
        measure("sealed_clones")
        measure("sealed_clones_noop_remount")
        result["before"] = []
        for tree in trees:
            row, ids = inspect(tree, names, dirs, sealed=True)
            row["matching_seed_clone_ids"] = sum(a == b for a, b in zip(ids, seed_ids))
            assert row["matching_seed_clone_ids"] == len(names)
            assert row["permission_sha256"] == result["seed"]["permission_sha256"], tree
            result["before"].append(row)
        measure("sealed_clones_after_readback")
        stamps = [stamp(tree, names, dirs) for tree in trees]
        measure("stamped_clones")
        measure("stamped_clones_noop_remount")
        result["after"] = []
        for tree, ts, before in zip(trees, stamps, result["before"]):
            row, ids = inspect(tree, names, dirs, sealed=False, timestamp=ts)
            row["matching_seed_clone_ids"] = sum(a == b for a, b in zip(ids, seed_ids))
            assert row["matching_seed_clone_ids"] == len(names)
            for key in ("permission_sha256", "content_sha256", "clone_id_sha256",
                        "refcount_sha256", "allocated_file_bytes", "private_stream_bytes"):
                assert row[key] == before[key], (tree, key)
            result["after"].append(row)
        result["status"] = "verified"
    finally:
        save()
        detach(image)
        shutil.rmtree(base)
        result["scratch_cleaned"] = not base.exists()
        save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=("staged", "fresh-immediate", "fresh-unsealed"),
                        default="staged")
    args = parser.parse_args()
    protocol(args.fixture, args.output, args.mode)
