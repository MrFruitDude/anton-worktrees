"""Measure stock Git and the exact RC6 seed checkout shim on compressed Btrfs."""

import argparse
from collections import Counter
import ctypes
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if HERE != Path("/bench"):
    base = HERE.parents[1]
    sys.path[:0] = [str(base), str(base / "public-corpus"), str(HERE.parents[3])]
import background_device_io as background
import capacity as cap
import device_io as device
from inventory import TREE, git, native_pack

ROOT = Path("/fixture")
RC6 = Path("/usr/bin/anton-release")
WRITER = Path("/usr/bin/strata-worktrees")
BUNDLE = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
RC6_SHA = "cd2c3ee219e62842382d08bf2a6a10b2267d7ae69ed32c8794a9e1e7dca09d07"
ORDERS = (("stock", "rc6", "rc6-readback"), ("rc6-readback", "rc6"))
LINKED = 12


def counts(root):
    used = cap.allocation(root)
    return dict(used=used, device=device.linux_stats(Path("/sys/block/vdb/stat").read_text()))


def output(args, env):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed: {result.stderr.decode(errors='replace')}")
    return result.stdout, result.stderr


def entries(repo, env):
    result = []
    for row in git(repo, env, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if row:
            desc, name = row.split(b"\t", 1)
            mode, kind, oid = desc.decode().split()
            assert kind == "blob"
            result.append((mode, oid, os.fsdecode(name)))
    assert len(result) == 6001
    return result


def object_id(path, mode):
    import hashlib
    if mode == "120000":
        data = os.fsencode(os.readlink(path))
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
    st = path.lstat()
    assert path.is_file() and not path.is_symlink()
    assert (mode == "100755") == bool(st.st_mode & 0o111)
    hash = hashlib.sha1(f"blob {st.st_size}\0".encode())
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            hash.update(block)
    return hash.hexdigest()


def pack_inventory(repo, env, packs):
    digest = {}
    oids = set()
    for pack in packs:
        index = pack.with_suffix(".idx")
        digest[pack.name] = dict(pack_bytes=pack.stat().st_size, index_bytes=index.stat().st_size,
                                 pack_sha256=cap.sha(pack), index_sha256=cap.sha(index))
        for row in git(repo, env, "verify-pack", "-v", index).decode().splitlines():
            oid = row.split()[0]
            if len(oid) == 40:
                assert oid not in oids
                oids.add(oid)
    expected = {row.split(" ", 1)[0] for row in git(repo, env, "rev-list", "--objects", "--all").decode().splitlines()}
    assert oids == expected
    return digest, sorted(oids)


def packed_assets(repo, seed, root, env, choices, original, reachable):
    manifest = root / "selected.tsv"
    selected = {row["oid"]: seed / row["paths"][0] for row in choices}
    manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in selected.items()))
    aligned = root / "aligned.pack"
    raw, _ = output([WRITER, "--pack-readback", aligned, manifest], env)
    manifest.unlink()
    normal = root / "normal.pack"
    native_pack(repo, env, normal, [oid for oid in reachable if oid not in selected])
    packdir = repo / ".git/objects/pack"
    installed = []
    for pack in (aligned, normal):
        inode = pack.stat().st_ino
        ident = git(repo, env, "index-pack", "--strict", pack).decode().strip().split()[-1]
        dest = packdir / f"pack-{ident}.pack"
        pack.replace(dest)
        pack.with_suffix(".idx").replace(dest.with_suffix(".idx"))
        assert dest.stat().st_ino == inode
        installed.append(dest)
    pack_inventory(repo, env, installed)
    for path in original:
        assert path not in installed
        path.unlink()
        path.with_suffix(".idx").unlink()
        path.with_suffix(".rev").unlink(missing_ok=True)
    spans = []
    for line in raw.decode().splitlines():
        oid, source, offset, length = line.split("\t")
        spans.append((oid, int(source), int(offset), int(length)))
    assert sum(row[-1] for row in spans) > 0 and {row[0] for row in spans} <= set(selected)
    assert git(repo, env, "fsck", "--full", "--strict") == b""
    return installed, spans


def extents(path):
    rows, offset = [], 0
    count = 256
    with path.open("rb") as stream:
        while True:
            data = bytearray(cap.MAP_HEADER.size + count * cap.MAP_EXTENT.size)
            cap.MAP_HEADER.pack_into(data, 0, offset, (1 << 64)-1-offset, 1, 0, count, 0)
            fcntl.ioctl(stream, cap.FIEMAP, data, True)
            _, _, _, mapped, _, _ = cap.MAP_HEADER.unpack_from(data)
            if not mapped:
                return rows
            for i in range(mapped):
                logical, physical, length, _, _, flags, *_ = cap.MAP_EXTENT.unpack_from(
                    data, cap.MAP_HEADER.size + i * cap.MAP_EXTENT.size
                )
                rows.append((logical, physical, length, flags))
            if flags & 1:
                return rows
            offset = logical + length


def trial(arm, pair):
    root = ROOT / "case"
    root.mkdir()
    home = ROOT / "home"
    home.mkdir(exist_ok=True)
    state = root / "state"
    trace = root / "seed.trace"
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", STRATA_HOME=str(state), STRATA_TRACE=str(trace),
               XDG_RUNTIME_DIR="/run/bench-user", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0")
    repo = root / "repo"
    volumes = {"empty": counts(root)}
    phases = {}

    def phase(name, fn):
        start = time.monotonic_ns()
        value = fn()
        elapsed = time.monotonic_ns()-start
        volumes[name] = counts(root)
        phases[name] = dict(command_ns=elapsed, through_flush_ns=time.monotonic_ns()-start)
        print(f"{arm}: {name} complete", file=sys.stderr, flush=True)
        return value

    phase("clone_bundle", lambda: git(root, env, "clone", "-q", "-b", "main", "/fixture.bundle", repo))
    assert git(repo, env, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
    git(repo, env, "config", "gc.auto", "0")
    paths = entries(repo, env)
    objects = json.loads(Path("/inventory.json").read_text())["blobs"]
    assert {oid for _, oid, _ in paths} == {row["oid"] for row in objects}
    choices = [row for row in objects if row["regular"] and row["content_bytes"] >= 65536]
    assert len(choices) == 230
    original = list((repo / ".git/objects/pack").glob("*.pack"))
    original_details, reachable = pack_inventory(repo, env, original)
    packs, spans, seed = original, [], None
    warm = None
    installed_identity = None
    exe = Path("/usr/bin/git")

    if arm != "stock":
        def install():
            output([RC6, "install"], env)
            output(["/usr/bin/systemctl", "--user", "stop", "strata-worktrees.timer"], env)
            installed = state / "bin/git"
            cli = home / ".local/bin/anton-worktrees"
            assert installed.is_symlink() and cap.sha(installed) == RC6_SHA
            assert cli.is_symlink() and os.path.samefile(cli, installed)
            env["PATH"] = f"{installed.parent}:/usr/bin:/bin"
            output([cli, "register", repo], env)
            return installed, cli

        exe, cli = phase("install_and_register_rc6", install)
        installed_identity = dict(
            cli=str(cli.relative_to(ROOT)), shim=str(exe.relative_to(ROOT)),
            cli_and_shim_same_inode=os.path.samefile(cli, exe),
            downloaded_cli_separate_inode=not os.path.samefile(cli, RC6),
            installed_cli_sha256=cap.sha(cli), next_path_git="/usr/bin/git",
        )
        warm_out, warm_err = phase("warm_sealed_seed", lambda: output([cli, "warm"], env))
        warm = {"reports": [json.loads(row) for row in warm_out.splitlines()],
                "diagnostic": warm_err.decode().replace(str(ROOT), "<fixture>").strip()}
        matches = list((state / "seeds").glob("**/tree"))
        if matches:
            seed, = matches
            assert seed.stat().st_ino == 256
            writable, _ = output(["/usr/bin/btrfs", "property", "get", "-ts", seed, "ro"], env)
            assert writable.strip() == b"ro=true"
        warm["sealed_seed"] = seed is not None

    if arm == "rc6-readback":
        assert seed, warm
        packs, spans = phase("repack_from_sealed_seed", lambda: packed_assets(
            repo, seed, root, env, choices, original, reachable))
    final_details, exact_oids = pack_inventory(repo, env, packs)
    assert exact_oids == reachable
    audit = Path("/bench/audit").exists()
    linked = [root / f"worktree-{i:02d}" for i in range(4 if audit else LINKED)]
    checkouts = []

    def checkout():
        for index, path in enumerate(linked):
            start = time.monotonic_ns()
            command = [exe, "-C", repo, "worktree", "add", "--detach", "--", path, "HEAD"]
            if audit and index == 0:
                command = ["/usr/bin/strace", "-ff", "-qq", "-s", "192", "-yy",
                           "-o", "/tmp/checkout-audit",
                           "-e", "trace=execve,ioctl,openat,mkdir,getxattr,listxattr,rename,renameat2",
                           *command]
            output(command, env)
            elapsed = time.monotonic_ns()-start
            assert git(path, env, "status", "--porcelain=v1") == b""
            hits = trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0
            checkouts.append(dict(create_ns=elapsed, through_status_ns=time.monotonic_ns()-start,
                                  seed_hits=hits, root_inode=path.stat().st_ino))

    phase("linked_worktrees", checkout)
    assert all(row["root_inode"] != 256 for row in checkouts)
    assert all(path.stat().st_dev == repo.stat().st_dev for path in linked)
    fixture_file = linked[0] / ".cross-check"
    fixture_file.write_bytes(b"link")
    hardlink = linked[1] / ".cross-hardlink"
    os.link(fixture_file, hardlink)
    assert fixture_file.stat().st_ino == hardlink.stat().st_ino
    renamed = linked[2] / ".cross-rename"
    fixture_file.rename(renamed)
    assert renamed.stat().st_ino == hardlink.stat().st_ino
    renamed.unlink()
    hardlink.unlink()
    sample = max(choices, key=lambda row: row["content_bytes"])
    name = sample["paths"][0]
    work_mappings = [extents(path / name) for path in linked]
    seed_mapping = extents(seed / name) if seed else []
    seed_physical = {row[1] for row in seed_mapping}
    matches_seed = [bool({row[1] for row in ext} & seed_physical) for ext in work_mappings]
    pack_mapping = extents(packs[0]) if spans else []
    pack_seeds = {row[1] for row in pack_mapping} & seed_physical
    for path in [repo, *linked, *([seed] if seed else [])]:
        for mode, oid, name in paths:
            assert object_id(path / name, mode) == oid, name
    edit = linked[-1] / sample["paths"][0]
    with edit.open("r+b") as stream:
        value = stream.read(1)
        stream.seek(0)
        stream.write(bytes([value[0] ^ 1]))
    assert git(linked[-1], env, "status", "--porcelain=v1").decode() == f" M {sample['paths'][0]}\n"
    assert all(object_id(path / sample["paths"][0], "100644") == sample["oid"]
               for path in [repo, *linked[:-1], *([seed] if seed else [])])
    git(linked[-1], env, "restore", "--", sample["paths"][0])
    assert all(git(path, env, "status", "--porcelain=v1") == b"" for path in [repo, *linked])
    assert git(repo, env, "fsck", "--full", "--strict") == b""
    assert pack_inventory(repo, env, packs)[0] == final_details
    details = None
    if audit:
        lines = [line for path in Path("/tmp").glob("checkout-audit.*")
                 for line in path.read_text().splitlines()]
        details = dict(
            native_adds=[line.replace(str(ROOT), "<fixture>") for line in lines
                         if 'execve("/usr/bin/git"' in line and '"worktree", "add"' in line],
            shim_control_queries=Counter(cmd for line in lines if 'execve("/usr/bin/git"' in line
                                         for cmd in ("rev-parse", "var", "config", "status")
                                         if f'"{cmd}"' in line),
            reflinks=sum("FICLONE" in line or "BTRFS_IOC_CLONE" in line for line in lines),
            relevant_rejections=[line.replace(str(ROOT), "<fixture>") for line in lines
                                 if any(error in line for error in ("EPERM", "EACCES", "EXDEV", "EOPNOTSUPP", "EINVAL"))
                                 and ("ioctl(" in line or ".strata-worktree-" in line)][:20],
            staging_dirs=sum("mkdir(" in line and ".strata-worktree-" in line for line in lines),
            seed_opens=[line.replace(str(ROOT), "<fixture>") for line in lines
                        if "openat(" in line and "/seeds/" in line][:20],
        )
    return dict(arm=arm, pair=pair, git_tree=TREE, verified_paths=len(paths), linked_worktrees=len(linked),
                original_pack=original_details, final_packs=final_details, object_count=len(exact_oids),
                warm=warm, installed_identity=installed_identity, checkouts=checkouts,
                volumes=volumes, phases=phases,
                pack_sharing=dict(cloned_bytes=sum(row[3] for row in spans),
                                  sample_oid=sample["oid"], seed_extent_hits=matches_seed,
                                  pack_seed_matching_physical_extents=len(pack_seeds)),
                strict_fsck=True, edit_isolated=True, cross_worktree_link_and_rename=True,
                syscall_audit=details)


def guest():
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        if libc.mount(b"/dev/vdb", b"/fixture", b"btrfs", 1024, b"compress=zstd:3"):
            raise OSError(ctypes.get_errno(), "mounting private volume")
        os.chown(ROOT, 1000, 1000)
        home = ROOT / "home"
        home.mkdir()
        os.chown(home, 1000, 1000)
        if "strata_arm=stock" not in Path("/proc/cmdline").read_text():
            subprocess.run(["/usr/bin/systemctl", "start", "bench-user.service"], check=True)
        child = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000,
                                        group=1000, extra_groups=[], text=True, stdin=subprocess.DEVNULL)
        print("STRATARESULT " + child.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def host(*, guest_driver=None, release_sha=RC6_SHA, default_orders=ORDERS,
         method="Independent zstd Btrfs KVM devices with the shipping RC6 installer and shim",
         release_name="rc6", check_runs=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", "--rc6", dest="release", required=True, type=Path)
    for opt in ("bundle", "inventory", "binary", "qemu", "bios-dir", "kernel", "parent", "output"):
        parser.add_argument("--" + opt, required=True, type=Path)
    parser.add_argument("--strace", type=Path, help="Run one separate RC6 diagnostic arm")
    args = parser.parse_args()
    assert not args.output.exists() and cap.sha(args.bundle) == BUNDLE and cap.sha(args.release) == release_sha
    args.git = Path("/usr/bin/git")
    args.files, args.bytes, args.worktrees, args.pairs, args.seed, args.idle = 6001, None, LINKED, 2, None, None
    args.source_sha256 = BUNDLE
    orders = (("rc6",),) if args.strace else default_orders
    if args.strace:
        args.worktrees, args.pairs = 4, 1
    create_disk, metadata, run = device.create_disk, device.metadata, subprocess.run

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            empty = root / "empty.xz"
            with tarfile.open(empty, "w:xz"):
                pass
            background.stage(root, empty)
            empty.unlink()
            (root / "etc/systemd/user/strata-worktrees.service").unlink()
            unit = root / "etc/systemd/system/bench.service"
            driver = "/bench/snapshots.py"
            if guest_driver is not None:
                driver = "/bench/experiment.py"
                shutil.copy2(guest_driver, root / driver.lstrip("/"))
            unit.write_text(unit.read_text().replace("/bench/background_device_io.py", driver))
            for file in (cap.__file__, HERE.parents[1] / "public-corpus/inventory.py"):
                shutil.copy2(file, root / "bench")
            shutil.copy2(__file__, root / "bench/snapshots.py")
            shutil.copy2(args.bundle, root / "fixture.bundle")
            shutil.copy2(args.inventory, root / "inventory.json")
            device.stage_binary(root, args.release, str(RC6))
            if args.strace:
                (root / "bench/audit").touch()
                device.stage_binary(root, args.strace, "/usr/bin/strace")
        else:
            size = 4 << 30
        create_disk(path, size, *mkfs)

    def boot(command, *positional, **options):
        if str(command[0]) == str(args.qemu):
            command = list(command)
            command[command.index("-m") + 1] = "3072"
            options.update(stdin=subprocess.DEVNULL, timeout=300)
            vm = run(command, *positional, **options)
            print(vm.stdout.split("STRATARESULT ")[0][-7000:], file=sys.stderr, flush=True)
            return vm
        return run(command, *positional, **options)

    def describe(args, _):
        return metadata(args, method) | {f"{release_name}_sha256": release_sha} | dict(
            status="RUNNING", orders=orders,
            inventory_sha256=cap.sha(args.inventory), git_tree=TREE)

    def verify(data):
        assert [row["arm"] for row in data["runs"]] == [arm for order in orders for arm in order]
        assert all(row["strict_fsck"] and row["edit_isolated"] for row in data["runs"])
        if check_runs is not None:
            check_runs(data["runs"])
        data["status"] = "COMPLETE"
        device.save(args.output, data)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(orders) for arm in order]),
          patch.object(device, "validate", verify), patch.object(subprocess, "run", boot)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        values = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split() if "=" in item)
        print(json.dumps(trial(values["strata_arm"], int(values["strata_pair"]))))
    else:
        host()
