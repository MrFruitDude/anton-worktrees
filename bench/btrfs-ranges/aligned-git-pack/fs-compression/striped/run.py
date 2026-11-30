"""Test payload-first compressed Git pack layout on private Btrfs guests."""
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if HERE == Path("/bench"):
    import experiment as exp
else:
    sys.path[:0] = [str(HERE.parent), str(HERE.parents[3])]
    import run as exp

ARMS = ("buffered", "striped")
ORDERS = [(pair, arm) for pair, order in enumerate((ARMS, ARMS[::-1])) for arm in order]
ENCODED = 0x8
SHARED = 0x2000


def extents(path):
    offset = 0
    count = 256
    rows = []
    with path.open("rb") as file:
        while True:
            data = bytearray(exp.base.MAP_HEADER.size + count * exp.base.MAP_EXTENT.size)
            exp.base.MAP_HEADER.pack_into(data, 0, offset, (1 << 64) - 1 - offset, 1, 0, count, 0)
            fcntl.ioctl(file, exp.base.FIEMAP, data, True)
            _, _, _, mapped, _, _ = exp.base.MAP_HEADER.unpack_from(data)
            if mapped == 0:
                break
            for i in range(mapped):
                logical, physical, length, _, _, flags, *_ = exp.base.MAP_EXTENT.unpack_from(
                    data, exp.base.MAP_HEADER.size + i * exp.base.MAP_EXTENT.size)
                assert physical and length > 0
                rows.append((logical, physical, length, flags))
            if flags & 1:
                break
            offset = logical + length
    return rows


def extent_summary(rows, spans):
    return dict(extent_count=len(rows),
                encoded_extents=sum(bool(flags & ENCODED) for _, _, _, flags in rows),
                allocation_units_by_extent_length=dict(Counter(length for _, _, length, _ in rows)),
                data_extents_crossing_payload_end=sum(
                    any(logical < start + length < logical + size for logical, _, size, _ in rows)
                    for _, start, _, length in spans))


def rewrite(target, raw, spans, arm):
    assert len(raw) > 32
    position = 0
    for _, start, _, length in spans:
        assert start >= position and length > 0
        assert start % exp.base.PAGE == length % exp.base.PAGE == 0
        position = start + length
    assert position <= len(raw) - 20

    def write(file, offset, data):
        if data:
            assert os.pwrite(file.fileno(), data, offset) == len(data)

    stage = {}
    with target.open("xb", buffering=0) as handle:
        if arm == "striped":
            start = exp.phase_start()
            os.ftruncate(handle.fileno(), len(raw))
            for _, packed, _, length in spans:
                write(handle, packed, raw[packed:packed + length])
            os.fsync(handle.fileno())
            stage["payload_write_and_fsync"] = exp.phase_end(start)
            first = extents(target)
            # Every pending gap must still be a hole before we write any framing.
            position = 0
            mapped_gaps = 0
            for _, packed, _, length in spans:
                if position < packed:
                    mapped_gaps += any(lo < packed and lo + extent_len > position
                                       for lo, _, extent_len, _ in first)
                position = packed + length
            stage["after_payload_only"] = extent_summary(first, spans) | {"mapped_gaps": mapped_gaps}
            start = exp.phase_start()
            position = 0
            for _, packed, _, length in spans:
                write(handle, position, raw[position:packed])
                position = packed + length
            write(handle, position, raw[position:])
            os.fsync(handle.fileno())
            stage["framing_write_and_fsync"] = exp.phase_end(start)
        elif arm == "grouped":
            chunk = 64 * 1024
            os.ftruncate(handle.fileno(), len(raw))
            for parity, tag in ((0, "even"), (1, "odd")):
                start = exp.phase_start()
                for offset in range(parity * chunk, len(raw), 2 * chunk):
                    write(handle, offset, raw[offset:offset + chunk])
                os.fsync(handle.fileno())
                stage[tag + "_write_and_fsync"] = exp.phase_end(start)
                if parity == 0:
                    stage["after_even_only"] = extent_summary(extents(target), spans)
        else:
            start = exp.phase_start()
            write(handle, 0, raw)
            os.fsync(handle.fileno())
            stage["buffered_write_and_fsync"] = exp.phase_end(start)
    assert target.read_bytes() == raw
    stage["final_pack"] = extent_summary(extents(target), spans)
    stage["pack_sha256"] = hashlib.sha256(raw).hexdigest()
    stage["payload_runs"] = len(spans)
    stage["payload_written_bytes"] = sum(length for _, _, _, length in spans)
    stage["framing_bytes"] = len(raw) - stage["payload_written_bytes"]
    return stage


def mapped_unit(rows, offset):
    for lo, physical, length, flags in rows:
        if lo <= offset < lo + length:
            return (physical if flags & ENCODED else physical + offset - lo, flags)
    raise AssertionError(f"no extent at {offset}")


def verify_share(trees, pack, files, spans):
    cache = {path: extents(path) for path in (pack, *(tree / oid for tree in trees for oid in files))}
    groups = Counter()
    samples = []
    for oid, start, offset, length in spans:
        for page in range(0, length, exp.base.PAGE):
            reference, flags = mapped_unit(cache[pack], start + page)
            assert flags & SHARED
            encoded = bool(flags & ENCODED)
            for tree in trees:
                address, observed = mapped_unit(cache[tree / oid], offset + page)
                assert observed & SHARED and bool(observed & ENCODED) == encoded
                if address != reference:
                    groups["mapping_mismatches"] += 1
                    if len(samples) < 4:
                        x = start + page
                        y = offset + page
                        samples.append(dict(pack_offset=x, target_offset=y,
                                            pack_extent=next(r for r in cache[pack] if r[0] <= x < r[0] + r[2]),
                                            target_extent=next(r for r in cache[tree / oid] if r[0] <= y < r[0] + r[2])))
            groups["encoded" if encoded else "unencoded"] += exp.base.PAGE
    mismatches = groups.pop("mapping_mismatches", 0)
    bytes_compared = sum(groups.values())
    lookups = bytes_compared // exp.base.PAGE * len(trees)
    return dict(unique_payload_bytes=bytes_compared,
                physical_bytes_by_encoding=dict(groups), disagreement_samples=samples,
                page_extent_lookups=lookups, equal_extent_address_lookups=lookups - mismatches,
                trees_compared=len(trees), pack_compared_extents=len(cache[pack]))


def trial(arm):
    assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
    assert arm in {"buffered", "striped", "grouped"}
    from cold_read import observe
    from unittest.mock import patch
    import cold_read

    original = exp.base.command
    state = {}

    def intercept(argv, env, **kwargs):
        if str(argv[0]) != "/usr/bin/strata-worktrees":
            return original(argv, env, **kwargs)
        assert len(argv) == 3 and "layout" not in state
        final, manifest = Path(argv[1]), argv[2]
        with tempfile.TemporaryDirectory(dir="/scratch", prefix="pack-reference-") as folder:
            reference = Path(folder) / "expected.pack"
            stream = original([argv[0], reference, manifest], env, **kwargs)
            raw = reference.read_bytes()
        data = [(oid, *map(int, numbers)) for oid, *numbers in
                (line.split("\t") for line in stream.decode().splitlines())]
        state["layout"] = rewrite(final, raw, data, arm)
        state["spans"] = data
        return stream

    def prove_before_reads(trees, pack, files):
        assert hashlib.sha256(pack.read_bytes()).hexdigest() == state["layout"]["pack_sha256"]
        state["physical_sharing"] = verify_share(trees, pack, files, state["spans"])
        if arm == "striped":
            assert not state["physical_sharing"]["disagreement_samples"]
        return observe(trees, pack, files)

    with tempfile.TemporaryDirectory(dir="/fixture", prefix=f"{arm}-") as folder:
        with patch.object(exp.base, "command", intercept), patch.object(cold_read, "observe", prove_before_reads):
            result = exp.measure(Path(folder), "aligned")
    result.update(arm=arm, stripe_setup=state["layout"], physical_sharing=state["physical_sharing"])
    return result


def host():
    import device_io as device

    create_disk, linux_host, run = device.create_disk, device.linux_host, subprocess.run
    orders = ORDERS
    if "--grouped" in sys.argv:
        sys.argv.remove("--grouped")
        orders = [(0, "buffered"), (0, "grouped"), (1, "grouped"), (1, "buffered")]

    def stage(image, size, *mkfs):
        if image.name == "root.ext4":
            root = Path(mkfs[-1])
            shutil.copy2(__file__, root / "bench/stripes.py")
            (root / "scratch").mkdir()
            (root / "scratch").chmod(0o1777)
            (root / "bench/preserve-inode").touch()
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/stripes.py --guest\n")
        create_disk(image, size, *mkfs)

    def measure(args):
        def validate(result):
            rows = result["runs"]
            assert [row["arm"] for row in rows] == [arm for _, arm in orders]
            assert len({row["stripe_setup"]["pack_sha256"] for row in rows}) == 1
            assert all(row["physical_sharing"]["unique_payload_bytes"] == row["accepted_from_pack"] for row in rows)
            result.update(status="COMPLETE", vm_order=orders, tree=exp.TREE, mount="compress=zstd:3",
                          reference_generation="same buffered producer on guest boot image in both arms")
            device.save(args.output, result)

        def boot(command, *positional, **options):
            if str(command[0]) == str(args.qemu):
                assert command[command.index("-smp") + 1] == "2"
                options.update(stdin=subprocess.DEVNULL, timeout=180)
            return run(command, *positional, **options)

        with (patch.object(device, "order", lambda _: orders), patch.object(device, "validate", validate),
              patch.object(subprocess, "run", boot)):
            linux_host(args)

    if "--object-reads" not in sys.argv:
        sys.argv.append("--object-reads")
    with patch.object(device, "create_disk", stage), patch.object(device, "linux_host", measure):
        exp.host()


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        exp.__file__ = __file__
        exp.guest()
    elif sys.argv[1:] == ["--trial"]:
        arm = next(word.split("=", 1)[1] for word in Path("/proc/cmdline").read_text().split()
                   if word.startswith("strata_arm="))
        print(json.dumps(trial(arm)))
    else:
        host()
