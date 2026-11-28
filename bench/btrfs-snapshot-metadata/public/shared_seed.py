"""Dedupe only a freshly Git-authored, same-commit Btrfs seed before snapshotting."""
from collections import Counter
import fcntl
import os
from pathlib import Path
import stat
import struct

import public_snapshot as base


def tracked_objects(tree):
    rows = base.helper.git(tree, "ls-files", "--stage", "-z", raw=True).split(b"\0")
    result = {}
    for row in filter(None, rows):
        info, name = row.split(b"\t", 1)
        mode, oid, stage = info.split()
        path = Path(os.fsdecode(name))
        assert stage == b"0" and not path.is_absolute() and ".." not in path.parts
        if mode in {b"100644", b"100755"}:
            result[path] = oid
    return result


def share(repo, seed):
    assert base.ROOT == Path("/fixture") and seed == base.ROOT / "seed"
    source_objects, seed_objects = tracked_objects(repo), tracked_objects(seed)
    assert source_objects == seed_objects
    counters = Counter()
    for path in source_objects:
        try:
            src = (repo / path).lstat()
            dst = (seed / path).lstat()
        except FileNotFoundError:
            continue
        assert stat.S_ISREG(src.st_mode) and stat.S_ISREG(dst.st_mode)
        assert (src.st_mode, src.st_size) == (dst.st_mode, dst.st_size)
        assert src.st_uid == dst.st_uid == os.getuid() and src.st_nlink == dst.st_nlink == 1
        if not src.st_size:
            continue
        counters["eligible_files"] += 1
        counters["eligible_bytes"] += src.st_size
        with os.fdopen(os.open(repo / path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
            with os.fdopen(os.open(seed / path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as dest:
                assert os.fstat(source.fileno()) == src and os.fstat(dest.fileno()) == dst
                request = bytearray(struct.pack("=QQHHIqQQiI", 0, src.st_size, 1, 0, 0,
                                                dest.fileno(), 0, 0, 0, 0))
                fcntl.ioctl(source, 0xC0189436, request, True)
                accepted, status = struct.unpack_from("=Qi", request, 40)
        counters[f"kernel_status_{status}"] += 1
        if status == 0:
            counters["accepted_bytes"] += accepted
        else:
            assert status != 1, f"Unexpected same-commit data mismatch: {path}"
    return dict(counters)


def run():
    previous_stock = base.stock
    observations = {}

    def stock(repo, target, revision):
        previous_stock(repo, target, revision)
        if target.name == "seed":
            payload, phase = base.measure(lambda: share(repo, target), flush=True)
            observations.update({"kernel_comparison": payload, "sharing_phase": phase})

    base.stock = stock
    row = base.run()
    assert observations
    seed = base.ROOT / "seed"
    seed_manifest = base.corpus.manifest(seed, base.ENV, verify_contents=True)
    assert seed_manifest["content_mismatches"] == 0
    assert seed_manifest["index_manifest_sha256"] == row["manifests"][0]["digest"]
    assert base.native_status(seed) == ""
    observations["seed_verified"] = True
    observations["source_equals_seed_physical_maps"] = [
        base.helper.mappings(base.ROOT / "source" / sample["path"])
        == base.helper.mappings(seed / sample["path"])
        for sample in row["unchanged_extent_samples"]
    ]
    row["source_to_seed_shared"] = observations
    return row


if __name__ == "__main__":
    try:
        print("RESULT " + base.json.dumps(run()), flush=True)
    except BaseException:
        base.traceback.print_exc()
    finally:
        base.vm.LIB.reboot(0x4321fedc)
