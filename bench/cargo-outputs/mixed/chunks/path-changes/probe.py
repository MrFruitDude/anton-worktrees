"""Verify a detached ext4 OverlayFS upper clone with a content-only checkpoint."""

import argparse
from collections import Counter
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ARCHIVE_TIME = 1_700_000_000_000_000_000
COMPACT = "target/compact.bin"


def payload(label, size):
    return hashlib.shake_256(label.encode()).digest(size)


def attributes(path):
    try:
        return {key: os.getxattr(path, key, follow_symlinks=False).hex()
                for key in sorted(os.listxattr(path, follow_symlinks=False))}
    except OSError as error:
        if error.errno != errno.ENOTSUP:
            raise
        return None


def inspect(root, digest):
    """Record path semantics and hardlink groups without opening devices or following symlinks."""
    entries, links = {}, {}
    for path in sorted([root, *root.rglob("*")]):
        rel = path.relative_to(root).as_posix()
        info = path.lstat()
        row = dict(mode=info.st_mode, uid=info.st_uid, gid=info.st_gid, mtime=info.st_mtime_ns,
                   nlink=info.st_nlink, attrs=attributes(path))
        if stat.S_ISREG(info.st_mode):
            row.update(size=info.st_size, sha256=digest(path))
            links.setdefault((info.st_dev, info.st_ino), []).append(rel)
        if stat.S_ISCHR(info.st_mode) or stat.S_ISBLK(info.st_mode):
            row["device"] = (os.major(info.st_rdev), os.minor(info.st_rdev))
            if stat.S_ISCHR(info.st_mode) and row["device"] == (0, 0):
                # The old OverlayFS work directory can hold another link to its whiteout.
                # The candidate has its own fresh work directory and verified path masks.
                row.pop("nlink")
        if stat.S_ISLNK(info.st_mode):
            row["target"] = os.readlink(path)
        entries[rel] = row
    return entries, sorted(names for names in links.values() if len(names) > 1)


def check_equal(actual, expected):
    current, current_links = actual
    prior, prior_links = expected
    for name in sorted(current.keys() | prior.keys()):
        assert current.get(name) == prior.get(name), (name, current.get(name), prior.get(name))
    assert current_links == prior_links


def allocated(roots):
    seen, bytes_by_kind = set(), Counter()
    for path in (entry for root in roots for entry in [root, *root.rglob("*")]):
        info = path.lstat()
        inode = (info.st_dev, info.st_ino)
        if inode in seen:
            continue
        seen.add(inode)
        kind = "directory" if stat.S_ISDIR(info.st_mode) else "nondirectory"
        bytes_by_kind[kind] += info.st_blocks * 512
    return dict(bytes_by_kind, total=sum(bytes_by_kind.values()))


def whiteout_links(layers):
    result = Counter()
    for path in layers.glob("upper-*/**/*"):
        info = path.lstat()
        if stat.S_ISCHR(info.st_mode) and info.st_rdev == os.makedev(0, 0):
            result[info.st_nlink] += 1
    return result


def git_check(capacity, trees):
    for tree in trees:
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == ""
        (tree / "tracked.txt").write_text("changed\n")
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == "M tracked.txt"
        capacity.command("git", "-C", tree, "restore", "tracked.txt")
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == ""
    return len(trees)


def recorded_inputs(groups, copy):
    left, right = groups[:2]
    names = [path for path, record in sorted(left["files"].items())
             if path not in right["files"] and 0 < record["bytes"] <= 262144]
    assert len(names) >= 3
    records = []
    for rel in names[:3]:
        path = Path(rel)
        assert path.parts[0] == "target" and ".." not in path.parts
        records.append((rel, copy(Path(left["root"]) / path), left["files"][rel]))
    return records


def fixture(root, recorded):
    common = {
        COMPACT: payload("compact origin", 2 << 20),
        "target/rename-src.bin": payload("rename source", 128 << 10),
        "target/delete.bin": b"removed lower file",
        "target/opaque/lower-child": b"removed lower directory contents",
        "target/private.bin": b"old private candidate",
    }
    inputs = [dict(common), {COMPACT: common[COMPACT], "target/delete.bin": common["target/delete.bin"]}]
    for rel, data, record in recorded:
        assert len(data) == record["bytes"] and hashlib.sha256(data).hexdigest() == record["sha256"]
        inputs[0][rel] = data
    groups = []
    for i, files in enumerate(inputs):
        tree = root / "input" / f"tree-{i:02}"
        inventory = {}
        for rel, data in files.items():
            path = tree / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            inventory[rel] = dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        groups.append(dict(root=str(tree), files=inventory))
    return groups, inputs


def mutate(trees, recorded):
    a, b = (tree / "target" for tree in trees)
    compact = a / "compact.bin"
    with compact.open("ab") as handle:
        handle.write(b"+content checkpoint\n")
    os.utime(compact, ns=(ARCHIVE_TIME, ARCHIVE_TIME))
    (a / "delete.bin").unlink()
    (a / "rename-src.bin").rename(a / "rename-dst.bin")
    shutil.rmtree(a / "opaque")
    (a / "opaque").mkdir()
    (a / "opaque" / "upper-child").write_bytes(b"fresh directory")
    created = a / "created.bin"
    created.write_bytes(payload("native create", 512 << 10))
    created.chmod(0o640)
    os.setxattr(created, "user.anton-test", b"native retained")
    os.utime(created, ns=(ARCHIVE_TIME, ARCHIVE_TIME))
    os.link(created, a / "hardlink.bin")
    (a / "link.bin").symlink_to("created.bin")
    (a / "private.bin").write_bytes(b"private replacement")
    (a / "private.bin").chmod(0o751)
    os.setxattr(a / "private.bin", "user.anton-test", b"private mode")
    os.utime(a / "private.bin", ns=(ARCHIVE_TIME, ARCHIVE_TIME))
    (a / "opaque").chmod(0o750)
    os.setxattr(a / "opaque", "user.directory-test", b"upper opacity")
    os.utime(a / "opaque", ns=(ARCHIVE_TIME, ARCHIVE_TIME))
    deleted, moved, copied = (row[0] for row in recorded)
    (trees[0] / deleted).unlink()
    (trees[0] / moved).rename(trees[0] / (moved + ".renamed"))
    added = trees[1] / copied
    added.parent.mkdir(parents=True, exist_ok=True)
    added.write_bytes(recorded[2][1])
    assert (b / "delete.bin").exists() and (b / "compact.bin").stat().st_size == 2 << 20


def check_view(trees, inputs, recorded):
    a, b = (tree / "target" for tree in trees)
    assert not (a / "delete.bin").exists() and (b / "delete.bin").is_file()
    assert not (a / "opaque" / "lower-child").exists()
    assert (a / "opaque" / "upper-child").read_bytes() == b"fresh directory"
    assert not (a / "rename-src.bin").exists()
    assert (a / "rename-dst.bin").read_bytes() == inputs[0]["target/rename-src.bin"]
    assert stat.S_IMODE((a / "private.bin").stat().st_mode) == 0o751
    assert os.getxattr(a / "private.bin", "user.anton-test") == b"private mode"
    assert (a / "private.bin").stat().st_mtime_ns == ARCHIVE_TIME
    assert stat.S_IMODE((a / "opaque").stat().st_mode) == 0o750
    assert os.getxattr(a / "opaque", "user.directory-test") == b"upper opacity"
    assert (a / "opaque").stat().st_mtime_ns == ARCHIVE_TIME
    assert os.path.samefile(a / "created.bin", a / "hardlink.bin")
    assert (a / "link.bin").is_symlink() and os.readlink(a / "link.bin") == "created.bin"
    assert (a / "link.bin").read_bytes() == payload("native create", 512 << 10)
    assert (a / "compact.bin").read_bytes() == inputs[0][COMPACT] + b"+content checkpoint\n"
    assert (b / "compact.bin").read_bytes() == inputs[1][COMPACT]
    deleted, moved, copied = (row[0] for row in recorded)
    assert not (trees[0] / deleted).exists()
    assert not (trees[0] / moved).exists()
    assert (trees[0] / (moved + ".renamed")).read_bytes() == recorded[1][1]
    assert (trees[1] / copied).read_bytes() == recorded[2][1]


def mounted_inputs(args, root, bench, inventory_groups):
    capacity, sha, read_input, mount = (bench[name] for name in ("capacity", "sha", "read_input", "mount"))

    def read(path):
        with read_input(path) as handle:
            return handle.read()

    recorded = recorded_inputs(inventory_groups, read)
    groups, inputs = fixture(root, recorded)
    inventory = root / "fixture.json"
    inventory.write_text(json.dumps({"groups": groups}))
    archive = root / "base.anton"
    base_pack = json.loads(capacity.command(args.base_packer, "pack", inventory, archive,
                                            "gear", "4096", "12", "0", "true"))
    base_sha = sha(archive)
    original, candidate = root / "original", root / "candidate"
    original.mkdir()
    candidate.mkdir()
    old_trees = capacity.make_trees(original, groups)
    new_trees = capacity.make_trees(candidate, groups)
    old_layers, new_layers = original / "layers", candidate / "layers"
    old_layers.mkdir()
    new_layers.mkdir()
    with mount(args.base_mount, archive, root) as (lower, _, _):
        with capacity.connect(old_layers, old_trees, lower):
            mutate(old_trees, recorded)
            check_view(old_trees, inputs, recorded)
            assert git_check(capacity, old_trees) == 2
            expected_views = [inspect(tree / "target", sha) for tree in old_trees]
            for mode in ("rb", "r+b"):
                with (old_trees[0] / COMPACT).open(mode) as held:
                    busy = subprocess.run(["umount", old_trees[0] / "target"], capture_output=True, text=True)
                    assert busy.returncode != 0 and "busy" in busy.stderr.lower()
                    assert os.path.ismount(old_trees[0] / "target")
                    assert held.read(8) == inputs[0][COMPACT][:8]
    assert not os.path.ismount(lower)
    for i in range(2):
        old = old_layers / f"upper-{i:02}"
        new = new_layers / old.name
        capacity.command("cp", "-a", "--", old, new)
        check_equal(inspect(new, sha), inspect(old, sha))
    whiteout_link_counts = dict(original=whiteout_links(old_layers), clone=whiteout_links(new_layers))
    old_raw = [inspect(old_layers / f"upper-{i:02}", sha) for i in range(2)]
    whiteouts = sum(row.get("device") == (0, 0) for entries, _ in old_raw for row in entries.values())
    assert whiteouts >= 4
    opaque = old_raw[0][0]["opaque"]["attrs"]
    assert opaque["user.overlay.opaque"] in ("79", "78")

    compact_raw = old_layers / "upper-00" / "compact.bin"
    compact_view = expected_views[0][0]["compact.bin"]
    assert stat.S_IMODE(compact_view["mode"]) == 0o644 and compact_view["attrs"] == {}
    assert compact_view["nlink"] == 1
    old_record = groups[0]["files"][COMPACT]
    expected = root / "expected.json"
    expected.write_text(json.dumps([dict(path=f"tree-00/{COMPACT}", before=old_record["sha256"],
                                         bytes=old_record["bytes"], after=sha(compact_raw),
                                         after_bytes=compact_raw.stat().st_size)]))
    rejected = root / "rejected.side"
    pack_full = subprocess.run([args.tool, "pack", archive, old_layers, expected, rejected],
                               text=True, capture_output=True)
    assert pack_full.returncode != 0 and not rejected.exists()
    assert "unsupported upper" in pack_full.stderr or "unexpected upper" in pack_full.stderr

    staging = root / "staging" / "upper-00"
    staging.mkdir(parents=True)
    with read_input(compact_raw) as source, (staging / "compact.bin").open("xb") as output:
        shutil.copyfileobj(source, output)
    sidecar = root / "pruned.side"
    pack = json.loads(capacity.command(args.tool, "pack-v2", archive, staging.parent, expected, sidecar))
    assert pack["files"] == 1 and pack["sidecar_version"] == 2
    shutil.rmtree(staging.parent)

    candidate_file = new_layers / "upper-00" / "compact.bin"
    with mount(args.mount_binary, archive, root, sidecar) as (lower, endpoint, _):
        exposed = lower / "tree-00" / COMPACT
        assert exposed.stat().st_size == compact_view["size"] and sha(exposed) == compact_view["sha256"]
        assert stat.S_IMODE(exposed.stat().st_mode) == stat.S_IMODE(compact_view["mode"])
        assert exposed.stat().st_uid == compact_view["uid"] and exposed.stat().st_gid == compact_view["gid"]
        portable_mtime = exposed.stat().st_mtime_ns
        assert portable_mtime != compact_view["mtime"]
        lower_attrs = attributes(exposed)
        assert not lower_attrs
        with capacity.connect(new_layers, new_trees, lower):
            for tree, baseline in zip(new_trees, expected_views):
                check_equal(inspect(tree / "target", sha), baseline)
        native_blocks = candidate_file.lstat().st_blocks * 512
        # Prune only the independently verified bytes. Restore the directory's logical mtime.
        info = candidate_file.parent.stat()
        candidate_file.unlink()
        os.utime(candidate_file.parent, ns=(info.st_atime_ns, info.st_mtime_ns))
        candidate_allocated = allocated(new_layers.glob("upper-*"))
        archive_blocks = archive.stat().st_blocks * 512
        sidecar_blocks = sidecar.stat().st_blocks * 512
        with capacity.connect(new_layers, new_trees, lower):
            check_view(new_trees, inputs, recorded)
            views = [inspect(tree / "target", sha) for tree in new_trees]
            expected_new = expected_views[0][0].copy()
            expected_new["compact.bin"] = compact_view | {
                "mtime": portable_mtime, "attrs": attributes(new_trees[0] / COMPACT)}
            check_equal(views[0], (expected_new, expected_views[0][1]))
            check_equal(views[1], expected_views[1])
            assert git_check(capacity, new_trees) == 2
            (new_trees[0] / "target" / "candidate-only").write_bytes(b"independent new generation")
            assert not (new_trees[1] / "target" / "candidate-only").exists()
            metrics = bench["telemetry"](endpoint)
            assert metrics["decode_errors"] == 0
    assert not os.path.ismount(lower)
    with mount(args.mount_binary, archive, root, sidecar) as (lower, _, _):
        with capacity.connect(new_layers, new_trees, lower):
            assert (new_trees[0] / "target" / "candidate-only").read_bytes() == b"independent new generation"
            (new_trees[0] / "target" / "candidate-only").unlink()
            check_view(new_trees, inputs, recorded)
    with mount(args.base_mount, archive, root) as (lower, _, _):
        with capacity.connect(old_layers, old_trees, lower):
            assert [inspect(tree / "target", sha) for tree in old_trees] == expected_views
            assert not (old_trees[0] / "target" / "candidate-only").exists()
            assert git_check(capacity, old_trees) == 2
    assert [inspect(old_layers / f"upper-{i:02}", sha) for i in range(2)] == old_raw
    assert all(not os.path.ismount(tree / "target") for tree in old_trees + new_trees)
    assert not os.path.ismount(lower) and sha(archive) == base_sha

    unsupported = [row for entries, _ in old_raw for name, row in entries.items()
                   if stat.S_ISREG(row["mode"])]
    return dict(state="complete", git_worktrees_per_generation=2, whiteouts=whiteouts,
                opaque_directory_marker=opaque["user.overlay.opaque"],
                detached_clone_metadata_verified=True, whiteout_link_counts=whiteout_link_counts,
                old_read_and_write_fds_block_unmount=True, old_generation_unchanged=True,
                strict_mtime_retention_verified_with_native_copy=True,
                new_private_write_persisted=True, mounts_closed=True, decoder=metrics,
                ordinary_paths_verified=sum(len(entries) for entries, _ in expected_views),
                actual_one_sided=dict(count=3, operations=["delete", "rename", "create"],
                                      selected_bytes=[len(data) for _, data, _ in recorded]),
                full_upper_rejected=dict(returncode=pack_full.returncode, created_sidecar=False),
                candidate_allocation=dict(retained_upper=candidate_allocated,
                                          removed_regular_allocated_bytes=native_blocks,
                                          base_archive_allocated_bytes=archive_blocks,
                                          sidecar_allocated_bytes=sidecar_blocks,
                                          fresh_work_directories=allocated(new_layers.glob("work-*"))),
                retained_regular_directory_entries=len(unsupported) - 1,
                portable_file_metadata=dict(mode=oct(stat.S_IMODE(compact_view["mode"])),
                                            original_mtime_ns=compact_view["mtime"],
                                            checkpoint_mtime_ns=portable_mtime,
                                            lower_xattr_listing_supported=lower_attrs is not None),
                initial_full_upper_allocation=allocated(old_layers.glob("upper-*")),
                initial_work_directory_allocation=allocated(old_layers.glob("work-*")),
                pack=pack, base_pack=base_pack,
                archive_sha256=base_sha, sidecar_sha256=sha(sidecar))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "base-packer", "base-mount", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new result path")
    current = os.readlink("/proc/self/ns/mnt")
    parent = os.environ.get("ANTON_PATH_CHANGE_PARENT_NS")
    if parent is None:
        env = os.environ | {"ANTON_PATH_CHANGE_PARENT_NS": current}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert current != parent
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                      GIT_CONFIG_COUNT="0")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        os.environ.pop(key, None)
    bench = runpy.run_path(str(HERE.parent / "recorded-resizes" / "compare.py"))
    inventory_sha = bench["sha"](args.inventory)
    assert inventory_sha == bench["INVENTORY"]
    groups = json.loads(args.inventory.read_bytes())["groups"]
    report = dict(state="running")
    try:
        with tempfile.TemporaryDirectory(prefix="path-changes-", dir=args.scratch) as temp:
            report.update(mounted_inputs(args, Path(temp), bench, groups))
        assert not Path(temp).exists() and bench["sha"](args.inventory) == inventory_sha
        report.update(scratch_removed=True, inventory_sha256=inventory_sha, kernel=os.uname().release,
                      scratch_filesystem=bench["capacity"].command("findmnt", "-T", args.scratch, "-no", "FSTYPE"),
                      runner_sha256=bench["sha"](Path(__file__)),
                      binary_sha256={name: bench["sha"](getattr(args, name))
                                     for name in ("base_packer", "base_mount", "tool", "mount_binary")})
    except BaseException as exc:
        report.update(state="failed", error_type=type(exc).__name__)
        raise
    finally:
        with args.output.open("x") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")


if __name__ == "__main__":
    main()
