"""PID 1 for isolated Git worktree creation and Btrfs subvolume snapshots."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import stat
import struct
import subprocess
import time
import traceback

import device_io as dio
import queue_guest as vm

ROOT = Path("/fixture")
HOME = Path("/tmp/fixture-home")
ENV = {
    "PATH": "/usr/bin:/bin", "HOME": str(HOME), "LANG": "C",
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}
BASE_PATHS = ("common", "left")
PROFILE = None
SCHEDULE = (
    ("base", ("common", "left")), ("next", ("common", "left")),
    ("other", ("common", "right")), ("base", ("common",)),
    ("next", ("common", "right")), ("other", ("common", "left")),
    ("next", ("common",)), ("other", ("common",)),
)


def process_cpu():
    own, children = (resource.getrusage(key) for key in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime


def cmd(*args, raw=False, stage=None, stdin=None, env=None):
    start = (time.perf_counter(), process_cpu()) if PROFILE is not None else None
    process = subprocess.run(args, env=env or ENV, input=stdin, capture_output=True, timeout=45)
    if start:
        assert stage is not None
        PROFILE.append({"command": stage, "wall_seconds": time.perf_counter() - start[0],
                        "process_cpu_seconds": process_cpu() - start[1]})
    if process.returncode:
        raise RuntimeError((str(args[0]), process.returncode,
                            process.stderr.decode("utf-8", "replace")[-1600:]))
    return process.stdout if raw else process.stdout.decode().strip()


def git(repo, *args, raw=False, env=None):
    return cmd("/usr/bin/git", "-C", repo, "-c", "user.name=Fixture",
               "-c", "user.email=fixture@example.invalid", "-c", "core.hooksPath=/dev/null",
               *args, raw=raw, stage="git " + args[0], env=env)


def btrfs(*args):
    return cmd("/usr/bin/btrfs", *args, stage="btrfs " + " ".join(args[:2]))


def measure(callback):
    start_device = vm.sample()
    start = time.perf_counter()
    cpu = vm.cpu()[1]
    result = callback()
    return result, {"wall_seconds": time.perf_counter() - start, "process_cpu_seconds": vm.cpu()[1] - cpu,
                    "device": dio.delta(start_device, vm.sample())}


def setup(repo):
    rng = random.Random(508)
    git(ROOT, "init", "-qb", "main", repo)
    for directory, count in (("common", 192), ("left", 128), ("right", 128)):
        (repo / directory).mkdir()
        for i in range(count):
            size = 200 + i % 240 if i % 5 else 32768
            (repo / directory / f"f{i:03d}").write_bytes(rng.randbytes(size))
    (repo / "link").symlink_to("common/f000")
    (repo / "README").write_bytes(b"Synthetic snapshot fixture\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    refs = {"base": git(repo, "rev-parse", "HEAD")}
    git(repo, "switch", "-qc", "next")
    for directory in ("common", "left"):
        for i in range(12):
            path = repo / directory / f"f{i:03d}"
            data = path.read_bytes()
            path.write_bytes(bytes([data[0] ^ 0x20]) + data[1:])
    (repo / "common/f001").chmod(0o755)
    (repo / "left/f015").unlink()
    (repo / "left/added").write_bytes(rng.randbytes(32768))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "next")
    refs["next"] = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-qc", "other", "main")
    for directory in ("common", "right"):
        for i in range(16, 28):
            path = repo / directory / f"f{i:03d}"
            data = path.read_bytes()
            path.write_bytes(bytes([data[0] ^ 0x08]) + data[1:])
    (repo / "right/f022").chmod(0o755)
    (repo / "link").unlink()
    (repo / "link").symlink_to("common/f001")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "other")
    refs["other"] = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "-q", "main")
    return refs


def stock(repo, target, revision, paths):
    git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", target, revision)
    git(target, "sparse-checkout", "set", "--cone", *paths)
    git(target, "reset", "--hard", revision)


def admin_path(tree, key):
    return Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", key))


def snapshot(repo, seed, target, seed_revision, revision, paths, refresh):
    start = seed_revision if refresh else revision
    git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", target, start)
    gitfile = target / ".git"
    marker = gitfile.read_bytes()
    assert marker.startswith(b"gitdir: ") and list(target.iterdir()) == [gitfile]
    gitfile.unlink()
    target.rmdir()
    btrfs("subvolume", "snapshot", seed, target)
    assert gitfile.read_bytes() == (seed / ".git").read_bytes() != marker
    pointer = target / ".fixture-git-pointer"
    pointer.write_bytes(marker)
    pointer.replace(gitfile)
    git(target, "config", "--worktree", "core.sparseCheckout", "true")
    git(target, "config", "--worktree", "core.sparseCheckoutCone", "true")
    info = admin_path(target, "info/sparse-checkout")
    info.parent.mkdir(exist_ok=True)
    info.write_bytes(admin_path(seed, "info/sparse-checkout").read_bytes())
    # Construct a target index through Git. Never copy the seed's captured stat data.
    git(target, "read-tree", "--reset", seed_revision)
    if refresh:
        omitted = [row[2:] for row in git(seed, "ls-files", "-t", "-z", raw=True).split(b"\0")
                   if row.startswith(b"S ")]
        assert omitted
        cmd("/usr/bin/git", "-C", target, "update-index", "--skip-worktree", "-z", "--stdin",
            stdin=b"\0".join(omitted) + b"\0", stage="git update-index --skip-worktree")
        cmd("/usr/bin/git", "-C", target, "update-index", "--refresh", stage="git update-index --refresh")
    git(target, "sparse-checkout", "set", "--cone", *paths)
    if refresh:
        git(target, "switch", "-q", "--detach", revision)
    else:
        git(target, "reset", "--hard", revision)


def contents(repo, revision, paths):
    result = {}
    for row in git(repo, "ls-tree", "-r", "--full-tree", "-z", revision, raw=True).split(b"\0")[:-1]:
        meta, name = row.decode().split("\t", 1)
        mode, kind, oid = meta.split(" ")
        assert kind == "blob"
        if "/" not in name or name.split("/")[0] in paths:
            result[name] = (mode, oid)
    return result


def verify(tree, repo, revision, paths):
    expected = contents(repo, revision, paths)
    assert git(tree, "rev-parse", "HEAD") == revision
    assert Path(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir")) == repo / ".git"
    materialized = {
        str(p.relative_to(tree)) for p in tree.rglob("*")
        if p.name != ".git" and (p.is_file() or p.is_symlink())
    }
    assert materialized == expected.keys(), (sorted(materialized - expected.keys())[:10],
                                             sorted(expected.keys() - materialized)[:10])
    digest = hashlib.sha256()
    for name, (mode, oid) in sorted(expected.items()):
        file = tree / name
        metadata = file.lstat()
        if mode == "120000":
            assert stat.S_ISLNK(metadata.st_mode)
            assert stat.S_IMODE(metadata.st_mode) == 0o777
            body = os.fsencode(file.readlink())
        else:
            assert stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1
            assert stat.S_IMODE(metadata.st_mode) == int(mode, 8) & 0o777
            body = file.read_bytes()
        assert hashlib.sha1(f"blob {len(body)}\0".encode() + body).hexdigest() == oid
        digest.update(f"{mode} {name}\0".encode() + hashlib.sha256(body).digest())
    return {"digest": digest.hexdigest(), "files": len(expected)}


def subvol_field(path, field):
    lines = btrfs("subvolume", "show", path).splitlines()
    row, = [line.strip().split(":", 1)[1].strip() for line in lines
            if line.strip().startswith(field + ":")]
    return row


def mappings(path):
    req = bytearray(32 + 56 * 32)
    struct.pack_into("=QQIIII", req, 0, 0, (1 << 64) - 1, 1, 0, 32, 0)
    with path.open("rb") as fd:
        fcntl.ioctl(fd, 0xC020660B, req, True)
    count, = struct.unpack_from("=I", req, 20)
    assert 0 < count < 32, count
    extents = [struct.unpack_from("=QQQ16xI", req, 32 + i * 56) for i in range(count)]
    assert extents[-1][3] & 1 and all(e[1] and not e[3] & ~0x2001 for e in extents)
    return [entry[:3] for entry in extents]


def sharing_sample(repo, trees, seed):
    path = Path("common/f125")
    source = (seed or repo) / path
    expected = mappings(source)
    return {"logical_bytes_per_file": source.stat().st_size, "target_count": len(trees),
            "equal_native_physical_maps": sum(mappings(tree / path) == expected for tree in trees),
            "against": "registered snapshot seed" if seed else "ordinary source checkout"}


def edit_isolation(repo, trees, seed):
    paths = [repo / "common/f127", *(x / "common/f127" for x in trees)]
    if seed:
        paths.append(seed / "common/f127")
    original = paths[0].read_bytes()
    assert all(path.read_bytes() == original for path in paths)
    chosen = paths[1]
    before = chosen.stat()
    time.sleep(1.05)
    modified = bytes([original[0] ^ 1]) + original[1:]
    with chosen.open("r+b") as file:
        file.write(modified)
        file.flush()
        os.fsync(file.fileno())
    os.utime(chosen, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = chosen.stat()
    assert after.st_mtime_ns == before.st_mtime_ns and after.st_size == before.st_size
    assert after.st_ino == before.st_ino and after.st_dev == before.st_dev
    assert chosen.read_bytes() == modified and all(path.read_bytes() == original for path in paths if path != chosen)
    assert git(trees[0], "status", "--porcelain", "--untracked-files=all") == "M common/f127"
    assert all(git(path, "status", "--porcelain", "--untracked-files=all") == "" for path in trees[1:])
    git(trees[0], "restore", "--", "common/f127")
    assert chosen.read_bytes() == original and git(trees[0], "status", "--porcelain") == ""
    return {"same_size": True, "mtime_restored_ns": True, "native_git_detected": True,
            "all_peer_bytes_unchanged": True, "restored_clean": True}


def later_config_edits(repo, trees, seed):
    # The index and tracked-file timestamps predate the edit. Probe each later
    # override immediately after restoring mtime and before normal status.
    relative = Path("common/f127")
    paths = [repo / relative, *(tree / relative for tree in trees)]
    if seed is not None:
        paths.append(seed / relative)
    original = paths[0].read_bytes()
    assert all(path.read_bytes() == original for path in paths)
    no_locks = ENV | {"GIT_OPTIONAL_LOCKS": "0"}
    matrix = {}
    for index, option in ((1, "core.trustctime=false"), (2, "core.checkStat=minimal")):
        tree = trees[index]
        file = tree / relative
        info = file.stat()
        time.sleep(1.05)
        with file.open("r+b") as dst:
            dst.write(bytes([original[0] ^ 1]))
            dst.flush()
            os.fsync(dst.fileno())
        os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
        status = git(tree, "-c", option, "status", "--porcelain", env=no_locks)
        assert status in {"", "M common/f127"}, status
        assert file.stat().st_mtime_ns == info.st_mtime_ns and file.stat().st_size == info.st_size
        baseline_status = git(tree, "status", "--porcelain", env=no_locks)
        assert baseline_status == "M common/f127"
        assert all(path.read_bytes() == original for path in paths if path != file)
        git(tree, "restore", "--", relative)
        assert file.read_bytes() == original and git(tree, "status", "--porcelain") == ""
        matrix[option] = {"later_override_detected_edit": bool(status),
                          "default_detected_edit_after_override": True,
                          "independent_bytes_unchanged": True, "mtime_restored_ns": True,
                          "native_optional_locks_disabled": True}
    return matrix


def guest():
    global PROFILE
    assert os.getpid() == 1 and Path("/snapshot-vm").exists()
    vm.mount("proc", "/proc", "proc")
    vm.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        vm.mount("devtmpfs", "/dev", "devtmpfs")
    options = dict(field.split("=", 1) for field in Path("/proc/cmdline").read_text().split() if "=" in field)
    arm, pair = options["arm"], int(options["pair"])
    method = options["snapshot_index"]
    assert method in {"reset", "refresh"}
    assert arm in {"stock", "snapshot"}
    HOME.mkdir()

    def mount():
        vm.mount("/dev/vdb", ROOT, "btrfs", 1024)

    def settled():
        dio.flush(ROOT, True)
        if vm.LIB.umount(os.fsencode(ROOT)):
            raise RuntimeError("private guest image unmount failed")
        mount()
        usage = vm.usage()
        return usage | {"total": sum(usage.values())}

    def flushed(function):
        value = function()
        dio.flush(ROOT, True)
        return value

    mount()
    empty = settled()
    control = vm.counter_control()
    repo, seed = ROOT / "repo", ROOT / "seed"
    revisions, source_setup = measure(lambda: flushed(lambda: setup(repo)))
    source_ready = settled()
    seed_timing = None
    if arm == "snapshot":
        def seed_setup():
            btrfs("subvolume", "create", seed)
            stock(repo, seed, revisions["base"], BASE_PATHS)
        _, seed_timing = measure(lambda: flushed(seed_setup))
        verify(seed, repo, revisions["base"], BASE_PATHS)
        assert git(seed, "status", "--porcelain") == ""
        seed_id = subvol_field(seed, "UUID")
    seeded = settled()
    trees, rows = [], []
    for i, (reference, paths) in enumerate(SCHEDULE):
        tree = ROOT / f"tree-{i:02d}"
        revision = revisions[reference]
        if arm == "snapshot":
            create = lambda: snapshot(repo, seed, tree, revisions["base"], revision, paths, method == "refresh")
        else:
            create = lambda: stock(repo, tree, revision, paths)
        PROFILE = []
        try:
            _, creation = measure(create)
            command_phases = PROFILE
        finally:
            PROFILE = None
        status, first = measure(lambda: git(tree, "status", "--porcelain", "--untracked-files=all"))
        assert status == ""
        if arm == "snapshot":
            assert subvol_field(tree, "Parent UUID") == seed_id
        files = verify(tree, repo, revision, paths)
        rows.append({"revision": reference, "sparse_paths": paths, "create": creation,
                     "first_status": first, "content": files, "create_commands": command_phases})
        trees.append(tree)
    catalog_admins = {git(tree, "rev-parse", "--absolute-git-dir") for tree in trees}
    assert len(catalog_admins) == len(trees)
    populated = settled()
    measurements = {k: {part: b[part] - a[part] for part in empty}
                    for k, (a, b) in {
                        "source_over_empty": (empty, source_ready),
                        "seed_over_source": (source_ready, seeded),
                        "final_over_empty": (empty, populated),
                        "seed_and_targets_over_source": (source_ready, populated),
                    }.items()}
    witness = sharing_sample(repo, trees, seed if arm == "snapshot" else None)
    edited = edit_isolation(repo, trees, seed if arm == "snapshot" else None)
    later = later_config_edits(repo, trees, seed if arm == "snapshot" else None)
    remove = subprocess.run(["/usr/bin/git", "-C", repo, "worktree", "remove", trees[-1]],
                            env=ENV, capture_output=True, timeout=30)
    return {"pair": pair, "arm": arm, "snapshot_index": method, "source_setup": source_setup, "seed_setup": seed_timing,
            "capacity": {"empty": empty, "source": source_ready, "seeded": seeded, "final": populated},
            "allocation": measurements, "checkout": rows, "counter_control": control,
            "git_version": cmd("/usr/bin/git", "--version"), "btrfs_progs": btrfs("--version"),
            "edits": edited, "later_git_config": later, "sharing_sample": witness, "snapshot_parent_verified": arm == "snapshot",
            "native_git_remove": {"exit": remove.returncode, "tree_still_exists": trees[-1].exists(),
                                  "errno_message": remove.stderr.decode().split(":")[-1].strip() if remove.stderr else None},
            "verified": True}


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(guest()), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        vm.LIB.reboot(0x4321fedc)
