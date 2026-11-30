"""Full public T3 source on fresh compressed Btrfs guests."""
import argparse
from collections import Counter
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if HERE != Path("/bench"):
    sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[1] / "public-corpus")]
import capacity as cap
from corpus_capacity import clone_worktrees, packed_layout
from inventory import environment, git

TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
BUNDLE_SHA = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
ARMS = ("stock", "shared", "aligned")
DIRECT = {"clone-layout", "pack-readback"}
ROOT = Path("/fixture")


def counters(root):
    used = cap.allocation(root)
    stats = list(map(int, Path("/sys/block/vdb/stat").read_text().split()))
    return dict(disk_used_bytes=used, read_bytes=stats[2] * 512, written_bytes=stats[6] * 512)


def timed(fn):
    start = time.monotonic_ns()
    result = fn()
    return (time.monotonic_ns() - start) / 1e6, result


def pack_dedupe(pack, spans, targets):
    errors = Counter()
    accepted = 0
    with pack.open("rb") as origin:
        for oid, packed_offset, work_offset, length in spans:
            request = bytearray(cap.DEDUP_HEADER.size + cap.DEDUP_RESULT.size)
            cap.DEDUP_HEADER.pack_into(request, 0, packed_offset, length, 1, 0, 0)
            with targets[oid].open("r+b") as target:
                cap.DEDUP_RESULT.pack_into(request, cap.DEDUP_HEADER.size, target.fileno(), work_offset, 0, 0, 0)
                try:
                    fcntl.ioctl(origin, cap.FIDEDUPERANGE, request, True)
                except OSError as error:
                    errors[errno.errorcode.get(error.errno, str(error.errno))] += 1
                    continue
            _, _, amount, status, _ = cap.DEDUP_RESULT.unpack_from(request, cap.DEDUP_HEADER.size)
            if status == 0:
                assert 0 <= amount <= length
                accepted += amount
                if amount != length:
                    errors["partial"] += 1
            else:
                errors["different" if status == 1 else errno.errorcode.get(-status, str(status))] += 1
    assert not errors["different"], errors
    return dict(attempted_bytes=sum(s[3] for s in spans), shared_logical_bytes=accepted, errors=dict(errors))


def read_paths(repo, env):
    entries = []
    for record in git(repo, env, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if record:
            header, pathname = record.split(b"\t", 1)
            mode, kind, oid = header.decode("ascii").split()
            assert kind == "blob" and mode in {"100644", "100755", "120000"}
            entries.append((mode, oid, os.fsdecode(pathname)))
    return entries


def content_id(path, mode):
    if mode == "120000":
        assert path.is_symlink()
        value = os.fsencode(os.readlink(path))
        return hashlib.sha1(f"blob {len(value)}\0".encode() + value).hexdigest()
    st = path.lstat()
    assert path.is_file() and not path.is_symlink()
    assert bool(st.st_mode & 0o111) == (mode == "100755")
    digest = hashlib.sha1(f"blob {st.st_size}\0".encode())
    with path.open("rb") as file:
        while contents := file.read(1 << 20):
            digest.update(contents)
    return digest.hexdigest()


def trial(arm, copies):
    root = ROOT / "case"
    root.mkdir()
    env = environment(root)
    repo = root / "repo"
    snapshots = {"empty": counters(root)}
    costs = {}
    costs["clone_bundle"], _ = timed(lambda: git(root, env, "clone", "-q", "-b", "main", "/fixture.bundle", repo))
    git(repo, env, "config", "gc.auto", "0")
    assert git(repo, env, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
    paths = read_paths(repo, env)
    inventory = json.loads(Path("/inventory.json").read_text())["blobs"]
    assert len(paths) == 6001 and len(inventory) == 5973
    assert {oid for _, oid, _ in paths} == {row["oid"] for row in inventory}
    choices = [row for row in inventory if row["regular"] and row["content_bytes"] >= 65536]
    assert len(choices) == 230
    print(f"{arm}: source ready", file=sys.stderr, flush=True)
    pack_phases = {}
    costs["build_strict_packs"], (packs, spans, chosen_paths) = timed(
        lambda: packed_layout(root, repo, env, choices if arm == "aligned" or arm in DIRECT else [], paths, pack_phases,
                              preserve_inode=Path("/bench/preserve-inode").exists(), writer_flags=["--" + arm] if arm in DIRECT else []))
    pack_files = {path for pack in packs for path in (pack, pack.with_suffix(".idx"))}
    packdir = repo / ".git/objects/pack"
    for extra in packdir.iterdir():
        if extra not in pack_files:
            assert extra.suffix in {".pack", ".idx", ".rev"}, extra.name
            extra.unlink()
    git(repo, env, "fsck", "--full", "--strict")
    hashes = {p.name: [cap.sha(p), cap.sha(p.with_suffix(".idx"))] for p in packs}
    pack_sizes = [{"pack": p.stat().st_size, "index": p.with_suffix(".idx").stat().st_size} for p in packs]
    snapshots["packed_source"] = counters(root)
    print(f"{arm}: packs ready", file=sys.stderr, flush=True)
    linked = [root / f"work-{position}" for position in range(copies)]
    costs["native_checkout"], _ = timed(lambda: [git(repo, env, "worktree", "add", "-q", "--detach", path, "HEAD")
                                                 for path in linked])
    snapshots["before_sharing"] = counters(root)
    print(f"{arm}: checkouts ready", file=sys.stderr, flush=True)
    if arm in DIRECT:
        share = dict(cloned_at_pack_creation=sum(s[3] for s in spans))
    elif spans:
        costs["pack_compare_and_share"], share = timed(lambda: pack_dedupe(packs[0], spans, chosen_paths))
    else:
        share = dict(attempted_bytes=0, shared_logical_bytes=0, errors={})
    snapshots["after_pack_sharing"] = counters(root)
    cloned = inline = 0
    if arm != "stock":
        regular = [name for mode, _, name in paths if mode != "120000"]
        costs["reflink_worktrees"], (cloned, inline) = timed(lambda: clone_worktrees(repo, linked, regular))
    snapshots["retained"] = counters(root)
    print(f"{arm}: sharing settled", file=sys.stderr, flush=True)
    for worktree in [repo, *linked]:
        assert not git(worktree, env, "status", "--porcelain=v1")
        for mode, oid, name in paths:
            assert content_id(worktree / name, mode) == oid, name
    sample = choices[0]
    target = linked[-1] / sample["paths"][0]
    with target.open("r+b") as stream:
        value = stream.read(1)
        stream.seek(0)
        stream.write(bytes([value[0] ^ 1]))
    assert content_id(target, "100644") != sample["oid"]
    assert git(linked[-1], env, "status", "--porcelain=v1").decode() == f" M {sample['paths'][0]}\n"
    for worktree in [repo, *linked[:-1]]:
        assert content_id(worktree / sample["paths"][0], "100644") == sample["oid"]
        assert not git(worktree, env, "status", "--porcelain=v1")
    git(linked[-1], env, "restore", "--", sample["paths"][0])
    assert not git(linked[-1], env, "status", "--porcelain=v1")
    assert content_id(target, "100644") == sample["oid"]
    assert hashes == {p.name: [cap.sha(p), cap.sha(p.with_suffix(".idx"))] for p in packs}
    git(repo, env, "fsck", "--full", "--strict")
    return dict(arm=arm, tracked_paths=len(paths), unique_blobs=len(inventory), pool=len(choices),
                eligible_logical_bytes=sum(row["content_bytes"] for row in choices),
                git_tree=TREE, linked_worktrees=copies, pack_sizes=pack_sizes, pack_and_index_sha256=hashes,
                samples=snapshots, timings_ms=costs, pack_timings_ns=pack_phases, pack_sharing=share,
                regular_paths_reflinked=cloned, inline_paths_skipped=inline,
                exact_checkout_ids_and_modes=True, strict_fsck=True, restored_edit_and_peer_isolation=True)


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        for source, path, fs in ((b"proc", b"/proc", b"proc"), (b"sysfs", b"/sys", b"sysfs"),
                                 (b"devtmpfs", b"/dev", b"devtmpfs"), (b"/dev/vdb", b"/fixture", b"btrfs")):
            if path == b"/dev" and Path("/dev/vdb").exists():
                continue
            if libc.mount(source, path, fs, 1024 if path == b"/fixture" else 0,
                          b"compress=zstd:3" if path == b"/fixture" else None):
                raise OSError(ctypes.get_errno(), os.fsdecode(path))
        assert any(" /fixture " in row and "compress=zstd:3" in row for row in Path("/proc/mounts").read_text().splitlines())
        os.chown(ROOT, 1000, 1000)
        result = subprocess.check_output([sys.executable, __file__, "--trial"], stdin=subprocess.DEVNULL,
                                         user=1000, group=1000, extra_groups=[], text=True)
        print("STRATARESULT " + result.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "inventory", "binary", "qemu", "kernel", "bios-dir", "parent", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--worktrees", type=int, choices=(4, 12), default=4)
    parser.add_argument("--reverse", action="store_true")
    parser.add_argument("--only", choices=(*ARMS, *sorted(DIRECT)))
    parser.add_argument("--compare-direction", action="store_true")
    parser.add_argument("--compare-readback", action="store_true")
    args = parser.parse_args()
    assert not args.output.exists() and cap.sha(args.bundle) == BUNDLE_SHA
    assert json.loads(args.inventory.read_text())["git_tree"] == TREE
    sys.path.insert(0, str(HERE.parents[3]))
    import device_io as device
    args.git = Path("/usr/bin/git")
    args.files, args.bytes, args.pairs, args.seed, args.idle = 6001, None, 1, None, None
    args.source_sha256 = BUNDLE_SHA
    create_disk, describe, run = device.create_disk, device.metadata, subprocess.run
    routes = ("shared", "aligned", "clone-layout") if args.compare_direction else ARMS
    if args.compare_readback:
        routes = ("shared", "clone-layout", "pack-readback")
    arm_order = (args.only,) if args.only else (routes[::-1] if args.reverse else routes)

    def stage(image, size, *format_options):
        if image.name == "root.ext4":
            root = Path(format_options[-1])
            shutil.copy2(__file__, root / "bench/full.py")
            for relative in ("capacity.py", "public-corpus/corpus_capacity.py", "public-corpus/inventory.py", "public-corpus/tail.py"):
                shutil.copy2(HERE.parents[1] / relative, root / "bench")
            if args.compare_direction or args.compare_readback or args.only in DIRECT:
                (root / "bench/preserve-inode").touch()
            shutil.copy2(args.bundle, root / "fixture.bundle")
            shutil.copy2(args.inventory, root / "inventory.json")
            (root / "linked-count").write_text(str(args.worktrees))
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/full.py --guest\n")
        else:
            size = 4 << 30
        create_disk(image, size, *format_options)

    def boot(command, *positional, **options):
        if str(command[0]) == str(args.qemu):
            command = list(command)
            command[command.index("-m") + 1] = "3072"
            assert command[command.index("-smp") + 1] == "2"
            options.update(stdin=subprocess.DEVNULL, timeout=240)
            vm = run(command, *positional, **options)
            diagnostic = vm.stdout.split("STRATARESULT ")[0]
            if diagnostic:
                print(diagnostic, file=sys.stderr, end="", flush=True)
            return vm
        return run(command, *positional, **options)

    def metadata(arguments, _):
        return describe(arguments, "Networkless 2-vCPU KVM; Btrfs data single / metadata DUP, compress=zstd:3") | dict(
            status="RUNNING", mount="compress=zstd:3", order=arm_order,
            git_tree=TREE, inventory_sha256=cap.sha(args.inventory), linked_worktrees=args.worktrees)

    def validate(result):
        assert [row["arm"] for row in result["runs"]] == list(arm_order)
        assert all(row["strict_fsck"] and row["restored_edit_and_peer_isolation"] for row in result["runs"])
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", metadata),
          patch.object(device, "order", lambda _: list(enumerate(arm_order))),
          patch.object(device, "validate", validate), patch.object(subprocess, "run", boot)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        arm = next(part.split("=", 1)[1] for part in Path("/proc/cmdline").read_text().split()
                   if part.startswith("strata_arm="))
        print(json.dumps(trial(arm, int(Path("/linked-count").read_text()))))
    else:
        host()
