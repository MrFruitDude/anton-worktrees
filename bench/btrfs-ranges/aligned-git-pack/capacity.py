"""Qualify ordinary and page-aligned Git packs on disposable native Btrfs."""

import argparse
from contextlib import ExitStack
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

PAGE = 4096
SIZE = 4 << 20
LINKED = 12
ASSETS = ("asset-a.bin", "asset-b.bin")
ARMS = ("ordinary", "worktree-share", "pack-share")
ORDERS = (ARMS, tuple(reversed(ARMS)))
GIT = "/usr/bin/git"
FIEMAP = 0xC020660B
FIDEDUPERANGE = 0xC0189436
MAP_HEADER = struct.Struct("=QQIIII")
MAP_EXTENT = struct.Struct("=QQQQQIIII")
DEDUP_HEADER = struct.Struct("=QQHHI")
DEDUP_RESULT = struct.Struct("=qQQiI")
# LAST and SHARED do not invalidate an unencoded physical mapping.
INVALID_MAPPING = 0x1F8E
INLINE = 0x200


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def command(args, env, **kwargs):
    if not kwargs.get("capture_output"):
        kwargs.setdefault("stderr", subprocess.PIPE)
    proc = subprocess.run(args, env=env, **kwargs)
    if proc.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed: {proc.stderr.decode(errors='replace')}")
    return proc.stdout


def git(env, path, *args, **kwargs):
    return command([GIT, "-C", path, *args], env, **kwargs)


def flush(root):
    libc = ctypes.CDLL(None, use_errno=True)
    handle = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if libc.syncfs(handle):
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno), root)
    finally:
        os.close(handle)


def allocation(root):
    flush(root)
    filesystem, = Path("/sys/fs/btrfs").glob("????????-????-????-????-????????????")
    section = filesystem / "allocation"
    return {category: int((section / category / "disk_used").read_text())
            for category in ("data", "metadata", "system")}


def timings(fn):
    started = time.monotonic_ns()
    value = fn()
    return time.monotonic_ns() - started, value


def maps(path):
    rows = []
    offset = 0
    count = 256
    data = bytearray(MAP_HEADER.size + count * MAP_EXTENT.size)
    with path.open("rb") as handle:
        while True:
            MAP_HEADER.pack_into(data, 0, offset, (1 << 64)-1-offset, 1, 0, count, 0)
            fcntl.ioctl(handle, FIEMAP, data, True)
            _, _, _, mapped, _, _ = MAP_HEADER.unpack_from(data)
            if not mapped:
                return rows
            for index in range(mapped):
                logical, physical, length, _, _, flags, *_ = MAP_EXTENT.unpack_from(
                    data, MAP_HEADER.size + index * MAP_EXTENT.size
                )
                if flags & INLINE:
                    rows.append((logical, None, length))
                else:
                    assert physical and not flags & INVALID_MAPPING, (path.name, flags)
                    rows.append((logical, physical, length))
            if flags & 1:
                return rows
            offset = logical + length


def union(intervals):
    total, end = 0, 0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def overlap(left, right):
    return union(left) + union(right) - union([*left, *right])


def intervals(extents):
    return [(physical, physical + length) for _, physical, length in extents
            if physical is not None]


def capacity(worktrees, pack, index):
    asset_maps = [maps(tree / name) for tree in worktrees for name in ASSETS]
    pack_map = maps(pack)
    mapped_working = [item for spans in asset_maps for item in intervals(spans)]
    mapped_pack = intervals(pack_map)
    mapped_index = intervals(maps(index))
    controls = [tree / "notes.txt" for tree in worktrees]
    controls_mapped = [item for path in controls for item in intervals(maps(path))]
    return dict(
        asset_worktree_union_bytes=union(mapped_working),
        pack_extent_bytes=union(mapped_pack),
        pack_index_extent_bytes=union(mapped_index),
        pack_worktree_overlap_bytes=overlap(mapped_working, mapped_pack),
        asset_worktree_pack_index_union_bytes=union([*mapped_working, *mapped_pack, *mapped_index]),
        union_with_text_control_bytes=union([*mapped_working, *mapped_pack, *mapped_index, *controls_mapped]),
        pack_logical_bytes=pack.stat().st_size,
        pack_index_logical_bytes=index.stat().st_size,
        text_control_logical_bytes=sum(path.stat().st_size for path in controls),
    )


def dedupe(source, start, length, destinations):
    data = bytearray(DEDUP_HEADER.size + len(destinations) * DEDUP_RESULT.size)
    DEDUP_HEADER.pack_into(data, 0, start, length, len(destinations), 0, 0)
    with ExitStack() as stack:
        origin = stack.enter_context(source.open("rb"))
        for index, (path, offset) in enumerate(destinations):
            target = stack.enter_context(path.open("r+b"))
            DEDUP_RESULT.pack_into(data, DEDUP_HEADER.size + index * DEDUP_RESULT.size,
                                   target.fileno(), offset, 0, 0, 0)
        fcntl.ioctl(origin, FIDEDUPERANGE, data, True)
        for index in range(len(destinations)):
            _, _, amount, status, _ = DEDUP_RESULT.unpack_from(
                data, DEDUP_HEADER.size + index * DEDUP_RESULT.size
            )
            assert status == 0 and amount == length, (source.name, start, amount, status)


def mapped_pieces(extents, start, length):
    pieces = []
    for logical, physical, size in extents:
        lo, hi = max(start, logical), min(start + length, logical + size)
        if lo < hi:
            assert physical is not None
            head = physical + lo - logical
            if pieces and pieces[-1][1] == head:
                pieces[-1] = (pieces[-1][0], head + hi - lo)
            else:
                pieces.append((head, head + hi - lo))
    assert sum(hi-lo for lo, hi in pieces) == length
    return pieces


def validate_spans(raw, blobs, pack):
    spans = []
    occupied = {oid: [] for oid in blobs}
    with pack.open("rb") as origin:
        for line in raw.decode("ascii").splitlines():
            oid, *coords = line.split("\t")
            assert oid in blobs and len(coords) == 3
            source, target, length = map(int, coords)
            assert source >= PAGE and target >= 0 and length > 0
            assert all(value % PAGE == 0 for value in (source, target, length))
            assert source + length <= pack.stat().st_size and target + length <= SIZE
            origin.seek(source)
            with blobs[oid].open("rb") as dest:
                dest.seek(target)
                assert origin.read(length) == dest.read(length)
            occupied[oid].append((target, target + length))
            spans.append((oid, source, target, length))
    assert all(occupied.values())
    assert all(union(rows) == sum(hi-lo for lo, hi in rows) for rows in occupied.values())
    return spans


def trial(root, arm, pair, producer, *, whole_volume=False):
    env = dict(HOME=str(root / "home"), PATH="/usr/bin:/bin", LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_OPTIONAL_LOCKS="0", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    command(["chattr", "+m", root], env)
    volume = {"empty": allocation(root)} if whole_volume else None
    repo = root / "source"
    times = {}

    def prepare():
        repo.mkdir()
        Path(env["HOME"]).mkdir()
        git(env, repo, "init", "-q", "-b", "main", "--object-format=sha1")
        git(env, repo, "config", "gc.auto", "0")
        for i, name in enumerate(ASSETS):
            (repo / name).write_bytes(random.Random(pair*10 + i).randbytes(SIZE))
        (repo / "notes.txt").write_text("non-asset Git object\n")
        (repo / "asset-link").symlink_to(ASSETS[0])
        git(env, repo, "add", ".")
        git(env, repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "fixture")
        return {git(env, repo, "rev-parse", f"HEAD:{name}", capture_output=True).decode().strip():
                repo / name for name in ASSETS}

    times["prepare_repo_ns"], blobs = timings(prepare)
    expected = {path.name: sha(path) for path in blobs.values()}
    temp_pack = root / "pending.pack"

    def generate():
        if arm == "pack-share":
            manifest = root / "manifest.tsv"
            manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in blobs.items()))
            raw = command([producer, temp_pack, manifest], env, stdout=subprocess.PIPE)
            manifest.unlink()
            return raw
        with temp_pack.open("wb") as stream:
            git(env, repo, "pack-objects", "--stdout",
                input=("\n".join(blobs) + "\n").encode(), stdout=stream)
        return b""

    times["generate_pack_ns"], raw = timings(generate)
    spans = validate_spans(raw, blobs, temp_pack) if raw else []
    assert bool(spans) == (arm == "pack-share")

    def install():
        with temp_pack.open("rb") as stream:
            reported = git(env, repo, "index-pack", "--stdin", "--strict", stdin=stream,
                           stdout=subprocess.PIPE).decode().strip().split()[-1]
        pack = repo / ".git/objects/pack" / f"pack-{reported}.pack"
        index = pack.with_suffix(".idx")
        assert sha(pack) == sha(temp_pack)
        listed = git(env, repo, "verify-pack", "-v", index, capture_output=True).decode()
        assert all(any(line.startswith(oid + " blob ") for line in listed.splitlines())
                   for oid in blobs)
        for oid in blobs:
            (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        temp_pack.unlink()
        return pack, index

    times["install_and_verify_pack_ns"], (pack, index) = timings(install)
    pack_hash, index_hash = sha(pack), sha(index)
    git(env, repo, "fsck", "--full", stdout=subprocess.PIPE)
    for oid, path in blobs.items():
        data = git(env, repo, "cat-file", "blob", oid, stdout=subprocess.PIPE)
        assert hashlib.sha256(data).hexdigest() == expected[path.name]
    linked = [root / f"linked-{i:02d}" for i in range(LINKED)]

    def create_linked():
        for path in linked:
            git(env, repo, "worktree", "add", "-q", "--detach", path, "HEAD")

    times["checkout_12_ns"], _ = timings(create_linked)
    trees = [repo, *linked]
    flush(root)
    before = capacity(trees, pack, index)
    if whole_volume:
        volume["before_sharing"] = allocation(root)
    assert before["pack_worktree_overlap_bytes"] == 0
    assert before["asset_worktree_union_bytes"] == len(trees) * len(ASSETS) * SIZE

    def share_pack():
        for oid, offset, work, length in spans:
            dedupe(pack, offset, length, [(blobs[oid], work)])

    def share_worktrees():
        for name in ASSETS:
            dedupe(repo / name, 0, SIZE, [(tree / name, 0) for tree in linked])

    if spans:
        times["share_pack_to_source_ns"], _ = timings(share_pack)
    if arm != "ordinary":
        times["share_source_to_worktrees_ns"], _ = timings(share_worktrees)
    times["flush_after_ns"], _ = timings(lambda: flush(root))
    after = capacity(trees, pack, index)
    if whole_volume:
        volume["after_sharing"] = allocation(root)
    shared_bytes = sum(length for _, _, _, length in spans)
    assert after["pack_worktree_overlap_bytes"] == shared_bytes
    assert after["asset_worktree_union_bytes"] == (
        len(ASSETS) * SIZE * (len(trees) if arm == "ordinary" else 1)
    )
    pack_mapping = maps(pack)
    for oid, offset, work, length in spans:
        native = mapped_pieces(pack_mapping, offset, length)
        for tree in trees:
            assert mapped_pieces(maps(tree / blobs[oid].name), work, length) == native

    def check_tree(tree, edited=None):
        for name in ASSETS:
            if name != edited:
                assert sha(tree / name) == expected[name]
        assert (tree / "notes.txt").read_text() == "non-asset Git object\n"
        assert os.readlink(tree / "asset-link") == ASSETS[0]
        status = git(env, tree, "status", "--porcelain=v1", stdout=subprocess.PIPE).decode()
        assert status == (f" M {edited}\n" if edited else "")

    for tree in trees:
        check_tree(tree)
    name = blobs[spans[0][0]].name if spans else ASSETS[0]
    offset = spans[0][2] if spans else PAGE
    modified = linked[-1] / name
    with modified.open("r+b") as stream:
        stream.seek(offset)
        original = stream.read(1)
        stream.seek(offset)
        stream.write(bytes([original[0] ^ 1]))
        stream.flush()
        os.fsync(stream.fileno())
    assert sha(modified) != expected[name]
    for tree in trees:
        check_tree(tree, edited=name if tree == linked[-1] else None)
    assert sha(pack) == pack_hash and sha(index) == index_hash
    fsck = git(env, repo, "fsck", "--full", stdout=subprocess.PIPE).decode().splitlines()
    return dict(
        arm=arm, pair=pair, timings_ns=times, before=before, after=after,
        aligned_spans=len(spans), aligned_bytes=shared_bytes,
        pack_sha256=pack_hash, index_sha256=index_hash, asset_sha256=expected,
        fsck_full_passed=True, fsck_stdout=fsck,
        native_index_pack_passed=True, edit_isolated=True, volume=volume,
    )


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    root = Path("/fixture")
    try:
        for name, directory, filesystem in ((b"proc", b"/proc", b"proc"),
                                            (b"sysfs", b"/sys", b"sysfs"),
                                            (b"devtmpfs", b"/dev", b"devtmpfs"),
                                            (b"/dev/vdb", b"/fixture", b"btrfs")):
            if directory == b"/dev" and Path("/dev/vdb").exists():
                continue
            status = libc.mount(name, directory, filesystem, 1024 if directory == b"/fixture" else 0, None)
            if status:
                raise OSError(ctypes.get_errno(), directory.decode())
        os.chown(root, 1000, 1000)
        result = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000,
                                         group=1000, extra_groups=[], text=True)
        print("STRATARESULT " + result.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def whole_volume_run(args, producer):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import device_io as device
    args.binary = producer
    args.git = Path(GIT)
    args.files, args.bytes, args.worktrees = len(ASSETS), SIZE, LINKED
    args.pairs, args.seed, args.idle = len(ORDERS), None, None
    args.source_sha256 = None
    args.parent = args.boot_parent
    create_disk, metadata = device.create_disk, device.metadata

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            shutil.copy2(__file__, root / "bench/capacity.py")
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/capacity.py --guest\n")
        create_disk(path, size, *mkfs)

    def describe(args, _):
        result = metadata(args, "Fresh isolated Btrfs vdb per trial, FIEMAP and Btrfs sysfs disk_used")
        result["orders"] = ORDERS
        result["status"] = "RUNNING"
        return result

    def verify(result):
        for index, order in enumerate(ORDERS):
            group = [row for row in result["runs"] if row["pair"] == index]
            assert [row["arm"] for row in group] == list(order)
            for field in ("asset_sha256",):
                assert all(row[field] == group[0][field] for row in group)
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage),
          patch.object(device, "metadata", describe),
          patch.object(device, "validate", verify),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(ORDERS) for arm in order])):
        device.linux_host(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producer", type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    for field in ("qemu", "bios-dir", "kernel", "boot-parent"):
        parser.add_argument("--" + field, type=Path)
    args = parser.parse_args()
    assert not args.output.exists()
    producer = args.producer.resolve(strict=True) if args.producer else None
    assert producer is None or os.access(producer, os.X_OK)
    if args.qemu:
        if not all((producer, args.bios_dir, args.kernel, args.boot_parent)):
            parser.error("isolated VM requires --producer, --bios-dir, --kernel and --boot-parent")
        whole_volume_run(args, producer)
        return
    if not args.scratch:
        parser.error("native host mode requires --scratch")
    scratch = args.scratch.resolve(strict=True)
    fs = subprocess.check_output(["findmnt", "-n", "-T", scratch, "-o", "FSTYPE"], text=True).strip()
    assert fs == "btrfs" and os.statvfs(scratch).f_frsize == PAGE
    orders = [list(arm for arm in order if producer or arm != "pack-share") for order in ORDERS]
    producer_sha = sha(producer) if producer else None
    result = dict(status="RUNNING", filesystem=fs, kernel=os.uname().release,
                  git=subprocess.check_output([GIT, "--version"], text=True).strip(),
                  linked_worktrees=LINKED, assets=len(ASSETS), asset_bytes=SIZE,
                  producer_sha256=producer_sha, orders=orders, trials=[])

    def checkpoint():
        stage = args.output.with_suffix(".tmp")
        stage.write_text(json.dumps(result, indent=2) + "\n")
        stage.replace(args.output)

    checkpoint()
    for pair, order in enumerate(orders, start=1):
        checksum = None
        for arm in order:
            with tempfile.TemporaryDirectory(prefix="git-pack-capacity-", dir=scratch) as directory:
                row = trial(Path(directory), arm, pair, producer)
            checksum = checksum or row["asset_sha256"]
            assert checksum == row["asset_sha256"]
            result["trials"].append(row)
            checkpoint()
            print(pair, arm, row["after"]["asset_worktree_pack_index_union_bytes"], flush=True)
    assert not producer or sha(producer) == producer_sha
    result["status"] = "COMPLETE" if producer else "ORDINARY_CONTROLS_ONLY"
    checkpoint()


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        values = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split() if "=" in item)
        with tempfile.TemporaryDirectory(dir="/fixture") as directory:
            row = trial(Path(directory), values["strata_arm"], int(values["strata_pair"]),
                        Path("/usr/bin/strata-worktrees"), whole_volume=True)
        print(json.dumps(row))
    else:
        main()
