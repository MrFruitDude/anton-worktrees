"""Compare Anton native range workers on fresh isolated Btrfs devices."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import struct
import subprocess
import sys
import time
import traceback
from unittest.mock import patch

if sys.argv[1:] not in (["--guest"], ["--trial"]):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import background_device_io as background
import device_io as device

ROOT = background.ROOT
FILES, SIZE, CHECKOUTS = 384, 65536, 3
ORDERS = (("git", "strata"), ("strata", "git")) * 2
ENVS = background.ENV


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(reflink, pair):
    source = ROOT / "source"
    source.mkdir()
    git = lambda root, *args: background.check("/usr/bin/git", "-C", root, *args)
    git(source, "init", "-q", "-b", "main")
    for index in range(FILES):
        (source / f"file-{index:04d}").write_bytes(random.Random(index).randbytes(SIZE))
    git(source, "add", ".")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "benchmark")
    paths = sorted(p.name for p in source.glob("file-*"))
    expected = [sha(source / name) for name in paths]
    rows = []
    for index in range(CHECKOUTS):
        target = ROOT / f"worktree-{index}"
        git(source, "worktree", "add", "--quiet", "-b", f"test-{index}", target, "HEAD")
        if reflink:
            for name in paths:
                with (source / name).open("rb") as read, (target / name).open("wb") as write:
                    fcntl.ioctl(write, 0x40049409, read.fileno())  # FICLONE
        assert not git(target, "status", "--porcelain")
        edited = paths[pair + index]
        with (target / edited).open("r+b") as update:
            byte = update.read(1)
            update.seek(0)
            update.write(bytes([byte[0] ^ 1]))
        rows.append((target, edited, sha(target / edited)))
    return source, rows, paths, expected


def extent(path):
    data = bytearray(32 + 56 * 8)
    struct.pack_into("=QQIIII", data, 0, 0, (1 << 64) - 1, 1, 0, 8, 0)
    with path.open("rb") as handle:
        fcntl.ioctl(handle, 0xC020660B, data, True)  # FIEMAP with sync
    count, = struct.unpack_from("=I", data, 20)
    assert count == 1
    _, physical, length, flags = struct.unpack_from("=QQQ16xI", data, 32)
    assert physical > 0 and length == SIZE
    return physical, bool(flags & 0x2000)


def trial(pair, arm):
    reflink = pair >= 2
    binary = Path("/usr/bin/strata-worktrees" if arm == "strata" else "/usr/bin/rc5")
    source, targets, names, expected = fixture(reflink, pair)
    background.check(binary, "register", source)
    device.flush(ROOT, True)
    sample_paths = [dir / names[-1] for dir in [source, *(row[0] for row in targets)]]
    before = [extent(path) for path in sample_paths]
    assert all(row[1] == reflink for row in before)
    assert len({row[0] for row in before}) == (1 if reflink else len(before))

    def sample():
        return device.linux_stats(Path("/sys/block/vdb/stat").read_text())

    control = background.pilot_control(sample)
    passes = []
    for _ in range(8):
        block_start = sample()
        cpu_start = resource.getrusage(resource.RUSAGE_CHILDREN)
        start = time.monotonic_ns()
        raw = background.check("nice", "-n", "15", "ionice", "-c", "3", binary, "maintain")
        ended = time.monotonic_ns()
        cpu_end = resource.getrusage(resource.RUSAGE_CHILDREN)
        device.flush(ROOT, True)
        block_end = sample()
        report = json.loads(raw)
        assert report["status"] in {"limited", "complete", "idle"}
        assert report["worktrees"] == CHECKOUTS + 1
        passes.append(dict(report=report, wall_ns=ended - start,
                           child_user_seconds=cpu_end.ru_utime - cpu_start.ru_utime,
                           child_system_seconds=cpu_end.ru_stime - cpu_start.ru_stime,
                           block_start=block_start, block_end=block_end,
                           block_io=device.delta(block_start, block_end)))
        if report["status"] == "idle":
            break
    assert passes[-1]["report"]["status"] == "idle"
    after = [extent(path) for path in sample_paths]
    assert len({row[0] for row in after}) == 1 and all(row[1] for row in after)
    checksums = []
    for tree, edited, digest in [(source, None, None), *targets]:
        next_hash = hashlib.sha256()
        expected_dirty = f" M {edited}\n" if edited else ""
        assert background.check("/usr/bin/git", "-C", tree, "status", "--porcelain") == expected_dirty
        for name, original in zip(names, expected):
            observed = sha(tree / name)
            assert observed == (digest if name == edited else original)
            next_hash.update(name.encode() + b"\0" + bytes.fromhex(observed))
        checksums.append(next_hash.hexdigest())
    return dict(pair=pair, arm=arm, binary_sha256=sha(binary),
                initial_layout="reflinked" if reflink else "independent",
                checkout_sha256=checksums, counter_control=control,
                before_sample_extent=before, after_sample_extent=after,
                phases=passes, edits=[row[1] for row in targets])


def guest(script=__file__):
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        for src, target, fs, flags in (
            ("proc", "/proc", "proc", 0), ("sysfs", "/sys", "sysfs", 0),
            ("/dev/vdb", str(ROOT), "btrfs", 1024),
        ):
            if target == str(ROOT) and not Path(src).exists():
                assert libc.mount(b"devtmpfs", b"/dev", b"devtmpfs", 0, None) == 0
            if libc.mount(os.fsencode(src), os.fsencode(target), os.fsencode(fs), flags, None):
                raise OSError(ctypes.get_errno(), f"mount {target}")
        background.check("chattr", "+m", ROOT)
        os.chown(ROOT, 1000, 1000)
        for name in ("home", "state"):
            child = ROOT / name
            child.mkdir(mode=0o700)
            os.chown(child, 1000, 1000)
        output = subprocess.check_output([sys.executable, script, "--trial"], user=1000,
                                         group=1000, extra_groups=[], env=ENVS, text=True)
        print("STRATARESULT " + output.strip(), flush=True)
    except Exception:
        traceback.print_exc()
        sys.stderr.flush()
    finally:
        libc.reboot(0x4321fedc)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qemu", "bios-dir", "kernel", "rc5", "candidate", "parent", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    args.binary = args.candidate.resolve(strict=True)
    args.git = Path("/usr/bin/git")
    args.files, args.bytes, args.worktrees = FILES, SIZE, CHECKOUTS
    args.pairs, args.seed, args.idle = len(ORDERS), None, None
    args.source_sha256 = None
    hashes = {"git": sha(args.rc5), "strata": sha(args.candidate)}
    assert len(set(hashes.values())) == 2

    create_disk, metadata, validate = device.create_disk, device.metadata, device.validate

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            for exe in ("nice", "ionice"):
                device.stage_binary(root, f"/usr/bin/{exe}")
            device.stage_binary(root, str(args.rc5.resolve()), "/usr/bin/rc5")
            for script in (Path(__file__), Path(background.__file__)):
                shutil.copy2(script, root / "bench")
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/run.py --guest\n")
        create_disk(path, size, *mkfs)

    def describe(args, method):
        row = metadata(args, method)
        row["binary_sha256"] = {"rc5": hashes["git"], "candidate": hashes["strata"]}
        row["arm_labels"] = {"git": "rc5", "strata": "candidate"}
        row["orders"] = ORDERS
        return row

    def verify(result):
        validate(result)
        for pair in range(len(ORDERS)):
            rows = [row for row in result["runs"] if row["pair"] == pair]
            assert all(row["binary_sha256"] == hashes[row["arm"]] for row in rows)
            assert rows[0]["edits"] == rows[1]["edits"]
            assert [p["report"] for p in rows[0]["phases"]] == [p["report"] for p in rows[1]["phases"]]
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage),
          patch.object(device, "metadata", describe),
          patch.object(device, "validate", verify),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(ORDERS) for arm in order])):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        config = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split()
                      if "=" in item)
        print(json.dumps(trial(int(config["strata_pair"]), config["strata_arm"])))
    else:
        host()
