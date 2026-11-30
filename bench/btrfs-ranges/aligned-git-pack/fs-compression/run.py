"""Compare Git and filesystem compression of real source on disposable Btrfs disks."""
import argparse
import ctypes
import fcntl
import hashlib
import json
import os
import resource
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import capacity as base

TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
COPIES = 12
ORDER = ("stock", "shared", "aligned")


def encoded(path):
    with path.open("rb") as handle:
        count = 256
        data = bytearray(base.MAP_HEADER.size + count * base.MAP_EXTENT.size)
        base.MAP_HEADER.pack_into(data, 0, 0, (1 << 64) - 1, 1, 0, count, 0)
        fcntl.ioctl(handle, base.FIEMAP, data, True)
        mapped = base.MAP_HEADER.unpack_from(data)[3]
        flags = [base.MAP_EXTENT.unpack_from(data, base.MAP_HEADER.size + i * base.MAP_EXTENT.size)[5]
                 for i in range(mapped)]
        return dict(sampled_extents=mapped, any_encoded=any(f & 8 for f in flags),
                    any_shared=any(f & 0x2000 for f in flags))


def counters(root):
    used = base.allocation(root)
    stat = list(map(int, Path("/sys/block/vdb/stat").read_text().split()))
    return dict(used=used, read_bytes=stat[2] * 512, written_bytes=stat[6] * 512)


def phase_start():
    cpu = sum(resource.getrusage(kind).ru_utime + resource.getrusage(kind).ru_stime
              for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return time.monotonic_ns(), cpu


def phase_end(start):
    ns, cpu = phase_start()
    return dict(wall_ms=(ns - start[0]) / 1e6, cpu_ms=(cpu - start[1]) * 1000)


def measure(root, arm):
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C", HOME=str(root), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    repo = root / "repo"
    g = lambda *args: base.git(env, repo, *args, stdout=subprocess.PIPE)
    files = json.loads(Path("/bench/input/files.json").read_text())
    result = dict(arm=arm, empty=counters(root), files=files, phases={})
    started = time.monotonic_ns()
    repo.mkdir()
    g("init", "-q", "--object-format=sha1")
    g("config", "gc.auto", "0")
    for oid in files:
        shutil.copyfile("/bench/input/" + oid, repo / oid)
    g("add", ".")
    g("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    packdir = repo / ".git/objects/pack"
    temp = root / "new.pack"
    spans = []
    phase = phase_start()
    if arm in ("aligned", "delta-base", "reverse", "clone-layout", "pack-readback"):
        manifest = root / "inputs.tsv"
        manifest.write_text("".join(f"{oid}\t{repo / oid}\n" for oid in files))
        flags = {"delta-base": ["--delta-base"], "clone-layout": ["--clone-layout"], "pack-readback": ["--pack-readback"]}.get(arm, [])
        data = base.command(["/usr/bin/strata-worktrees", *flags, temp, manifest], env, stdout=subprocess.PIPE)
        spans = [(oid, int(pos), int(offset), int(length)) for oid, pos, offset, length in
                 (line.split("\t") for line in data.decode().splitlines())]
        manifest.unlink()
        if arm == "reverse":
            from reverse import rebuild
            new_pack = root / "physical.pack"
            result["reverse"] = rebuild(temp, new_pack, spans, {oid: repo / oid for oid in files})
            assert base.sha(new_pack) == base.sha(temp)
            new_pack.replace(temp)
    else:
        with temp.open("wb") as stream:
            base.git(env, repo, "pack-objects", "--stdout", input=("\n".join(files) + "\n").encode(),
                     stdout=stream)
    result["phases"]["pack"] = phase_end(phase)
    phase = phase_start()
    if Path("/bench/preserve-inode").exists():
        # Index this inode in place. Reading the pack through stdin would allocate a second copy.
        packid = g("index-pack", "--strict", temp).decode().strip().split()[-1]
        pack = packdir / f"pack-{packid}.pack"
        temp.rename(pack)
        temp.with_suffix(".idx").rename(pack.with_suffix(".idx"))
    else:
        with temp.open("rb") as stream:
            packid = base.git(env, repo, "index-pack", "--stdin", "--strict",
                              stdin=stream, stdout=subprocess.PIPE).decode().split()[-1]
        pack = packdir / f"pack-{packid}.pack"
        temp.unlink()
    for oid in files:
        (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
    result["phases"]["index_install"] = phase_end(phase)
    phase = phase_start()
    trees = [repo]
    for i in range(COPIES):
        tree = root / f"work-{i}"
        g("worktree", "add", "-q", "--detach", tree)
        trees.append(tree)
    result["phases"]["native_creates"] = phase_end(phase)
    result.update(before=counters(root), setup_ms=(time.monotonic_ns() - started) / 1e6,
                  logical_pack_bytes=pack.stat().st_size, edges=len(spans))
    started = time.monotonic_ns()
    phase = phase_start()
    for oid, pos, offset, length in spans:
        if arm not in ("reverse", "clone-layout", "pack-readback"):
            base.dedupe(pack, pos, length, [(repo / oid, offset)])
    if arm != "stock":
        for oid, info in files.items():
            base.dedupe(repo / oid, 0, info["size"], [(tree / oid, 0) for tree in trees[1:]])
    after = counters(root)
    result["phases"]["share_and_sync"] = phase_end(phase)
    result.update(after=after, share_flush_ms=(time.monotonic_ns() - started) / 1e6,
                  accepted_from_pack=sum(s[-1] for s in spans), pack_mapping=encoded(pack),
                  source_mapping={oid: encoded(repo / oid) for oid in files})
    if Path("/bench/cold_read.py").exists():
        from cold_read import observe
        result["worktree_reads"] = observe(trees, pack, files)
    if Path("/bench/measure-git-reads").exists():
        from cold_read import observe_objects
        result["object_reads"] = observe_objects(trees, pack, files, env)
    for tree in trees:
        for oid, info in files.items():
            assert base.sha(tree / oid) == info["sha256"]
        assert not base.git(env, tree, "status", "--porcelain", stdout=subprocess.PIPE)
    oid = next(iter(files))
    target = trees[-1] / oid
    pack_hash = base.sha(pack)
    with target.open("r+b") as handle:
        old = handle.read(1)
        handle.seek(0)
        handle.write(bytes([old[0] ^ 1]))
    assert base.git(env, trees[-1], "status", "--porcelain", stdout=subprocess.PIPE).strip() == b"M " + oid.encode()
    assert all(base.sha(tree / oid) == files[oid]["sha256"] for tree in trees[:-1])
    assert g("cat-file", "blob", oid) == (repo / oid).read_bytes()
    assert base.sha(pack) == pack_hash
    g("fsck", "--full")
    result.update(verified_worktrees=COPIES + 1, clean_before_edit=True, edit_isolated=True, fsck=True)
    return result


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
                raise OSError(ctypes.get_errno(), path.decode())
        os.chown("/fixture", 1000, 1000)
        print("STRATARESULT " + subprocess.check_output([sys.executable, __file__, "--trial"],
              user=1000, group=1000, extra_groups=[], text=True).strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def host():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "binary", "qemu", "kernel", "bios-dir", "parent", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--delta-compare", action="store_true")
    parser.add_argument("--read-probe", action="store_true")
    parser.add_argument("--object-reads", action="store_true")
    parser.add_argument("--direction", choices=("rebuild", "direct", "readback"))
    args = parser.parse_args()
    assert not args.output.exists()
    sys.path.insert(0, str(HERE.parents[2]))
    import device_io as device
    args.git = Path("/usr/bin/git")
    args.files, args.bytes, args.worktrees, args.pairs = 8, None, COPIES, 2
    args.seed = args.idle = None
    args.source_sha256 = base.sha(args.bundle)
    create_disk = device.create_disk

    def stage(image, image_size, *mkfs):
        if image.name == "root.ext4":
            root = Path(mkfs[-1])
            shutil.copy2(__file__, root / "bench/experiment.py")
            shutil.copy2(base.__file__, root / "bench/capacity.py")
            if args.direction:
                (root / "bench/preserve-inode").touch()
                shutil.copy2(HERE / "reverse.py", root / "bench/reverse.py")
            if args.object_reads:
                (root / "bench/measure-git-reads").touch()
            if args.read_probe or args.object_reads:
                shutil.copy2(HERE / "cold_read.py", root / "bench/cold_read.py")
            inputs = root / "bench/input"
            inputs.mkdir()
            with tempfile.TemporaryDirectory(dir=args.parent) as temp:
                subprocess.run(["git", "clone", "-q", "--bare", str(args.bundle), temp], check=True)
                def output(*a):
                    return subprocess.check_output(["git", "-C", temp, *a])
                assert output("rev-parse", "main^{tree}").decode().strip() == TREE
                files = {}
                for row in output("ls-tree", "-lrz", "main").split(b"\0"):
                    if not row:
                        continue
                    header, path = row.split(b"\t", 1)
                    mode, kind, oid, size = header.split()
                    if mode in (b"100644", b"100755") and path.endswith((b".ts", b".tsx")):
                        files[oid.decode()] = (int(size), path.decode())
                selected = {}
                for oid, (size, path) in sorted(files.items(), key=lambda p: (-p[1][0], p[0]))[:args.files]:
                    data = output("cat-file", "blob", oid)
                    (inputs / oid).write_bytes(data)
                    selected[oid] = dict(size=size, source_path=path, sha256=hashlib.sha256(data).hexdigest())
                (inputs / "files.json").write_text(json.dumps(selected))
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/experiment.py --guest\n")
        create_disk(image, image_size, *mkfs)

    arms = ("shared", "aligned", "delta-base") if args.delta_compare else ORDER
    if args.direction:
        arms = ("shared", "aligned", "reverse" if args.direction == "rebuild" else "clone-layout")
    if args.direction == "readback":
        arms = ("shared", "clone-layout", "pack-readback")
    orders = [(i, arm) for i, route in enumerate((arms, arms[::-1])) for arm in route]
    def verify(result):
        assert [row["arm"] for row in result["runs"]] == [arm for _, arm in orders]
        assert all(row["files"] == result["runs"][0]["files"] for row in result["runs"])
        result.update(status="COMPLETE", measure="All Btrfs disk_used above empty, data single, metadata DUP",
                      tree=TREE, mount="compress=zstd:3", vm_order=orders)
        device.save(args.output, result)
    with (patch.object(device, "create_disk", stage), patch.object(device, "validate", verify),
          patch.object(device, "order", lambda _: orders)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert Path("/strata-bench-vm").is_file() and os.getuid() == 1000
        arm = next(s.split("=")[1] for s in Path("/proc/cmdline").read_text().split() if s.startswith("strata_arm="))
        with tempfile.TemporaryDirectory(dir="/fixture") as tmp:
            print(json.dumps(measure(Path(tmp), arm)))
    else:
        host()
