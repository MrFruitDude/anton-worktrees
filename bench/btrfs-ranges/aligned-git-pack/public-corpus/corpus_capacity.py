"""Measure full public-corpus Git pack layouts on isolated native Btrfs volumes."""

import argparse
import ctypes
import fcntl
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import capacity as cap
from inventory import ARCHIVE_SHA, FILES, TREE, digest, eligible, environment, git, native_pack, prepare
from tail import replace_unpublished, tail_dedupe

ARMS = ("ordinary", "worktree-share", "hybrid", "decline")
TAIL_ARMS = ("worktree-share", "hybrid-tail")
FICLONE = 0x40049409
ROOT = Path("/fixture")


def choose(rows, minimum=None):
    return [row for row in rows if (eligible(row) if minimum is None else eligible(row, minimum))]


def packed_layout(root, repo, env, chosen, paths, times, *, preserve_inode=False, clone_layout=False):
    packs, spans = [], []
    eligible_paths = {}
    representatives = {oid: path for mode, oid, path in paths if mode in {"100644", "100755"}}

    def install(temp):
        if preserve_inode:
            expected = digest(temp)
            name = git(repo, env, "index-pack", "--strict", temp).decode().strip().split()[-1]
            pack = repo / ".git/objects/pack" / f"pack-{name}.pack"
            temp.replace(pack)
            temp.with_suffix(".idx").replace(pack.with_suffix(".idx"))
            assert digest(pack) == expected
        else:
            with temp.open("rb") as stream:
                name = git(repo, env, "index-pack", "--stdin", "--strict", stdin=stream).decode().split()[-1]
            pack = repo / ".git/objects/pack" / f"pack-{name}.pack"
            assert digest(pack) == digest(temp)
            temp.unlink()
        return pack

    if chosen:
        manifest = root / "selected.tsv"
        eligible_paths = {row["oid"]: repo / representatives[row["oid"]] for row in chosen}
        manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in eligible_paths.items()))
        temp = root / "aligned.pack"
        times["generate_aligned_ns"], raw = cap.timings(lambda: cap.command(
            ["/usr/bin/strata-worktrees", *(["--clone-layout"] if clone_layout else []), temp, manifest], env, stdout=subprocess.PIPE))
        times["install_aligned_ns"], pack = cap.timings(lambda: install(temp))
        packs.append(pack)
        for line in raw.decode().splitlines():
            oid, source, work, length = line.split("\t")
            source, work, length = map(int, (source, work, length))
            path = eligible_paths[oid]
            assert length > 0 and all(v % cap.PAGE == 0 for v in (source, work, length))
            assert source >= 0 and work >= 0 and work + length <= path.stat().st_size
            assert source + length <= pack.stat().st_size
            with pack.open("rb") as origin, path.open("rb") as target:
                origin.seek(source)
                target.seek(work)
                assert origin.read(length) == target.read(length)
            spans.append((oid, source, work, length))
        for oid in eligible_paths:
            own = [(work, work + length) for item, _, work, length in spans if item == oid]
            assert cap.union(own) == sum(hi-lo for lo, hi in own)
            assert cap.union(own) == eligible_paths[oid].stat().st_size // cap.PAGE * cap.PAGE
        manifest.unlink()

    normal_oids = None
    if eligible_paths:
        object_list = git(repo, env, "rev-list", "--objects", "--all").decode().splitlines()
        normal_oids = [line.split(" ", 1)[0] for line in object_list if
                       line.split(" ", 1)[0] not in eligible_paths]
    temp = root / "normal.pack"
    times["generate_normal_ns"], _ = cap.timings(lambda: native_pack(repo, env, temp, normal_oids))
    times["install_normal_ns"], normal = cap.timings(lambda: install(temp))
    packs.append(normal)
    git(repo, env, "prune-packed")
    objects = repo / ".git/objects"
    assert not any(path.is_file() for path in objects.glob("[a-f0-9][a-f0-9]/*"))
    git(repo, env, "fsck", "--full")
    return packs, spans, eligible_paths


def clone_worktrees(repo, trees, regular):
    cloned, inline_or_empty = 0, 0
    for name in regular:
        origin = repo / name
        size = origin.stat().st_size
        # A file with no separately addressable extent remains Git checkout data.
        if size <= cap.PAGE and not cap.intervals(cap.maps(origin)):
            inline_or_empty += 1
            continue
        with origin.open("rb") as donor:
            for tree in trees:
                target = tree / name
                original = target.stat()
                with target.open("wb") as dest:
                    fcntl.ioctl(dest, FICLONE, donor.fileno())
                os.utime(target, ns=(original.st_atime_ns, original.st_mtime_ns))
            cloned += 1
    return cloned, inline_or_empty


def trial(arm, count):
    print(f"{arm}: start", file=sys.stderr, flush=True)
    root = ROOT / "scenario"
    root.mkdir()
    subprocess.run(["/usr/bin/chattr", "+m", root], check=True)
    volume = {"empty": cap.allocation(root)}
    source_info = json.loads(Path("/inventory.json").read_text())
    repo = root / "repo"
    env = environment(root)
    times = {}
    times["prepare_ns"], paths = cap.timings(lambda: prepare(repo, env, Path("/source.tgz")))
    print(f"{arm}: source prepared", file=sys.stderr, flush=True)
    assert TREE == source_info["git_tree"]
    assert {oid for _, oid, _ in paths} == {row["oid"] for row in source_info["blobs"]}
    selected = choose(source_info["blobs"])
    assert [r["oid"] for r in selected] == [r["oid"] for r in source_info["blobs"] if r["selected"]]
    maximum = max(row["content_bytes"] for row in source_info["blobs"])
    selected_here = selected if arm in {"hybrid", "hybrid-tail"} else []
    if arm == "decline":
        selected_here = choose(source_info["blobs"], maximum + 1)
        assert not selected_here
    packs, spans, eligible_paths = packed_layout(root, repo, env, selected_here, paths, times)
    print(f"{arm}: packs installed", file=sys.stderr, flush=True)
    assert bool(spans) == (arm in {"hybrid", "hybrid-tail"} and bool(selected))
    package_hashes = {p.name: [digest(p), digest(p.with_suffix(".idx"))] for p in packs}
    pack_sizes = [dict(pack_bytes=p.stat().st_size, index_bytes=p.with_suffix(".idx").stat().st_size)
                  for p in packs]
    linked = [root / f"linked-{n:02d}" for n in range(count)]

    def checkout():
        for tree in linked:
            git(repo, env, "worktree", "add", "-q", "--detach", tree, "HEAD")

    times["checkout_ns"], _ = cap.timings(checkout)
    print(f"{arm}: {count} linked checkouts created", file=sys.stderr, flush=True)
    volume["before_sharing"] = cap.allocation(root)
    assert len(selected) == 1  # Exact pinned corpus positive control.
    selected_oid = selected[0]["oid"]
    selected_name = selected[0]["paths"][0]
    all_trees = [repo, *linked]
    initial_sample = [cap.intervals(cap.maps(tree / selected_name)) for tree in all_trees]
    assert cap.union([span for pieces in initial_sample for span in pieces]) == sum(
        cap.union(pieces) for pieces in initial_sample
    )
    asset_digest = digest(repo / selected_name)
    assert hashlib_git_blob(repo / selected_name) == selected_oid

    def share_pack():
        for oid, origin, work, length in spans:
            cap.dedupe(packs[0], origin, length, [(eligible_paths[oid], work)])

    if spans:
        times["share_pack_to_source_ns"], _ = cap.timings(share_pack)
    tail = None
    if arm == "hybrid-tail":
        volume["after_pack_body"] = cap.allocation(root)
        times["unpin_tail_ns"], tail = cap.timings(lambda: tail_dedupe(repo / selected_name, root))
        if not tail.get("mapped_eof_shared"):
            replacement_spans = [(origin, work, length) for oid, origin, work, length in spans
                                 if oid == selected_oid]
            times["replace_unpublished_ns"], _ = cap.timings(
                lambda: replace_unpublished(repo / selected_name, packs[0], replacement_spans)
            )
            tail["unpublished_replacement"] = True
        volume["after_tail"] = cap.allocation(root)
    cloned, inline_or_empty = 0, 0
    if arm in {"worktree-share", "hybrid", "hybrid-tail"}:
        regular = [path for mode, _, path in paths if mode != "120000"]
        times["share_source_to_worktrees_ns"], (cloned, inline_or_empty) = cap.timings(
            lambda: clone_worktrees(repo, linked, regular)
        )
    volume["after_sharing"] = cap.allocation(root)
    print(f"{arm}: extents staged and synced", file=sys.stderr, flush=True)
    active_maps = [cap.maps(tree / selected_name) for tree in all_trees]
    if arm in {"hybrid", "worktree-share", "hybrid-tail"}:
        assert all(cap.intervals(maps) == cap.intervals(active_maps[0]) for maps in active_maps)
    for oid, origin, work, length in spans:
        assert oid == selected_oid
        expected = cap.mapped_pieces(cap.maps(packs[0]), origin, length)
        assert all(cap.mapped_pieces(maps, work, length) == expected for maps in active_maps)
    assert all(digest(tree / selected_name) == asset_digest for tree in all_trees)
    assert all(not git(tree, env, "status", "--porcelain=v1") for tree in all_trees)

    edit = linked[-1] / selected_name
    with edit.open("r+b") as stream:
        initial = stream.read(1)
        stream.seek(0)
        stream.write(bytes([initial[0] ^ 1]))
        stream.flush()
        os.fsync(stream.fileno())
    assert digest(edit) != asset_digest
    assert all(digest(tree / selected_name) == asset_digest for tree in all_trees[:-1])
    assert all(not git(tree, env, "status", "--porcelain=v1") for tree in all_trees[:-1])
    assert git(linked[-1], env, "status", "--porcelain=v1").decode() == f" M {selected_name}\n"
    assert package_hashes == {p.name: [digest(p), digest(p.with_suffix(".idx"))] for p in packs}
    git(repo, env, "fsck", "--full")
    return dict(
        arm=arm, pair=0, files=FILES, git_tree=TREE, source_archive_sha256=ARCHIVE_SHA,
        linked_worktrees=count, selected=[row["oid"] for row in selected_here],
        selected_spans=len(spans), pack_worktree_overlap_bytes=sum(span[3] for span in spans),
        eligible_asset_sha256=asset_digest, pack_sizes=pack_sizes,
        pack_and_index_sha256=package_hashes, fsck_full_passed=True, edit_isolated=True,
        regular_paths_reflinked=cloned, inline_or_empty_paths_uncloned=inline_or_empty,
        refusal_threshold=maximum+1 if arm == "decline" else None,
        volume=volume, timings_ns=times, tail=tail,
        no_eligible_producer_declined=arm == "decline" and not spans,
    )


def hashlib_git_blob(path):
    import hashlib
    raw = path.read_bytes()
    return hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()


def validate(result):
    runs = result["runs"]
    order, = result["orders"]
    assert [row["arm"] for row in runs] == list(order)
    assert len({row["eligible_asset_sha256"] for row in runs}) == 1
    assert all(row["fsck_full_passed"] and row["edit_isolated"] for row in runs)
    assert all(row["git_tree"] == TREE and row["files"] == FILES for row in runs)
    assert all(row["linked_worktrees"] == runs[0]["linked_worktrees"] for row in runs)
    assert all(row["volume"]["empty"] == runs[0]["volume"]["empty"] for row in runs)
    if "decline" in order:
        decline = runs[-1]
        assert decline["no_eligible_producer_declined"] and not decline["selected"]
        assert len(decline["pack_sizes"]) == 1
        assert "generate_aligned_ns" not in decline["timings_ns"]
    else:
        tail = runs[-1]["tail"]
        assert tail["inode_mode_size_mtime_and_bytes_verified"]
        assert tail.get("mapped_eof_shared") or tail.get("unpublished_replacement")
    # A fresh native pack may use different delta choices across invocations.
    result["status"] = "COMPLETE"


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        for name, path, fs in ((b"proc", b"/proc", b"proc"), (b"sysfs", b"/sys", b"sysfs"),
                               (b"devtmpfs", b"/dev", b"devtmpfs"), (b"/dev/vdb", b"/fixture", b"btrfs")):
            if path == b"/dev" and Path("/dev/vdb").exists():
                continue
            if libc.mount(name, path, fs, 1024 if path == b"/fixture" else 0, None):
                raise OSError(ctypes.get_errno(), path.decode())
        os.chown(ROOT, 1000, 1000)
        result = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000, group=1000,
                                         extra_groups=[], text=True)
        print("STRATARESULT " + result.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def host():
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import device_io as device

    parser = argparse.ArgumentParser(description=__doc__)
    for opt in ("archive", "inventory", "producer", "qemu", "bios-dir", "kernel", "parent", "output"):
        parser.add_argument("--" + opt, type=Path, required=True)
    parser.add_argument("--worktrees", type=int, choices=(4, 12), default=12)
    parser.add_argument("--tail-followup", action="store_true")
    args = parser.parse_args()
    order = TAIL_ARMS if args.tail_followup else ARMS
    assert not args.output.exists() and digest(args.archive) == ARCHIVE_SHA
    assert json.loads(args.inventory.read_text())["git_tree"] == TREE
    args.git, args.binary = Path("/usr/bin/git"), args.producer
    args.files, args.bytes, args.pairs, args.seed, args.idle = FILES, None, 1, None, None
    args.source_sha256 = ARCHIVE_SHA
    create_disk, metadata = device.create_disk, device.metadata
    run = subprocess.run

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            for filename in (__file__, Path(__file__).with_name("inventory.py"),
                             Path(__file__).with_name("tail.py"), cap.__file__):
                shutil.copy2(filename, root / "bench")
            shutil.copy2(args.archive, root / "source.tgz")
            shutil.copy2(args.inventory, root / "inventory.json")
            (root / "linked-count").write_text(str(args.worktrees))
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/corpus_capacity.py --guest\n")
        else:
            size = 4 << 30
        create_disk(path, size, *mkfs)

    def describe(args, _):
        row = metadata(args, "Isolated Btrfs vdb; profile-aware data/metadata/system disk_used after syncfs")
        row.update(status="RUNNING", inventory_sha256=digest(args.inventory), orders=[order])
        return row

    def verify(result):
        validate(result)
        device.save(args.output, result)

    def boot(command, *positional, **options):
        if Path(str(command[0])) != args.qemu:
            return run(command, *positional, **options)
        command = list(command)
        command[command.index("-m") + 1] = "3072"
        command = [item.replace("cache=none", "cache=writeback") if isinstance(item, str)
                   else item for item in command]
        with tempfile.NamedTemporaryFile(dir=args.parent, prefix="public-pack-vm-", mode="w+") as log:
            try:
                vm = run(command, *positional, **(options | {"stdout": log, "timeout": 240}))
            except subprocess.TimeoutExpired:
                log.seek(0)
                raise RuntimeError(log.read()[-4000:]) from None
            log.seek(0)
            vm.stdout = log.read()
            return vm

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(0, arm) for arm in order]),
          patch.object(device, "validate", verify), patch.object(subprocess, "run", boot)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        cmdline = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
        print(json.dumps(trial(cmdline["strata_arm"], int(Path("/linked-count").read_text()))))
    else:
        host()
