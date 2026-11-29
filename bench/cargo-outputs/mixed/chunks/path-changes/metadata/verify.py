"""Measure a metadata-bearing checkpoint through the same detached-upper experiment."""

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import statistics
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
EXACT_MTIME = 1_700_000_000_123_456_789
EXPECTED_MODE = 0o640


def observations(path, command):
    info = path.stat()
    return dict(atime_ns=info.st_atime_ns, ctime_ns=info.st_ctime_ns,
                inode=info.st_ino, device=info.st_dev, blocks=info.st_blocks,
                blksize=info.st_blksize, rdev=info.st_rdev, birthtime=command("stat", "-c", "%w", path))


def no_xattrs(path):
    assert os.listxattr(path) == []
    try:
        os.getxattr(path, "user.not-present")
    except OSError as error:
        assert error.errno == errno.ENODATA
    else:
        raise AssertionError("absent xattr unexpectedly exists")


def run(args, root, prior, bench, recorded_groups):
    capacity, sha, read_input, mount = (bench[key] for key in ("capacity", "sha", "read_input", "mount"))
    inspect, check_equal = (prior[key] for key in ("inspect", "check_equal"))
    compact = prior["COMPACT"]

    def read(path):
        with read_input(path) as handle:
            return handle.read()

    recorded = prior["recorded_inputs"](recorded_groups, read)
    groups, contents = prior["fixture"](root, recorded)
    manifest = root / "fixture.json"
    manifest.write_text(json.dumps(dict(groups=groups)))
    archive = root / "base.anton"
    capacity.command(args.base_packer, "pack", manifest, archive, "gear", "4096", "12", "0", "true")
    archive_sha = sha(archive)
    old, new = root / "old", root / "new"
    old.mkdir()
    new.mkdir()
    old_trees, new_trees = (capacity.make_trees(store, groups) for store in (old, new))
    old_layers, new_layers = old / "layers", new / "layers"
    old_layers.mkdir()
    new_layers.mkdir()

    with mount(args.base_mount, archive, root) as (lower, _, _):
        with capacity.connect(old_layers, old_trees, lower):
            prior["mutate"](old_trees, recorded)
            prior["check_view"](old_trees, contents, recorded)
            path = old_trees[0] / compact
            path.chmod(EXPECTED_MODE)
            os.utime(path, ns=(EXACT_MTIME + 5_000_000_000, EXACT_MTIME))
            no_xattrs(path)
            assert prior["git_check"](capacity, old_trees) == 2
            expected_views = [inspect(tree / "target", sha) for tree in old_trees]
            old_fields = observations(path, capacity.command)
    for i in range(2):
        source = old_layers / f"upper-{i:02}"
        candidate = new_layers / source.name
        capacity.command("cp", "-a", "--", source, candidate)
        check_equal(inspect(candidate, sha), inspect(source, sha))

    stages = root / "stages"
    raw = old_layers / "upper-00" / "compact.bin"
    stage = stages / "upper-00" / raw.name
    stage.parent.mkdir(parents=True)
    capacity.command("cp", "-a", "--", raw, stage)
    oracle = root / "changes.json"
    original = groups[0]["files"][compact]

    def oracle_for(data):
        oracle.write_text(json.dumps([dict(path=f"tree-00/{compact}",
                                          before=original["sha256"], bytes=original["bytes"],
                                          after=hashlib.sha256(data).hexdigest(), after_bytes=len(data))]))

    original_bytes = contents[0][compact]
    final = read(stage)
    oracle_for(final)

    def pack(command, out):
        result, timing = bench["timed"](lambda: capacity.command(
            args.tool, command, archive, stages, oracle, out), children=True)
        return json.loads(result), timing

    v2, v4 = root / "v2.side", root / "v4.side"
    sample = {"pack-v2": [], "pack-v4": []}
    for repeat in range(7):
        order = ("pack-v2", "pack-v4") if repeat % 2 == 0 else ("pack-v4", "pack-v2")
        for command in order:
            stage.chmod(0o644 if command == "pack-v2" else EXPECTED_MODE)
            target = root / f"{command}-{repeat}.side"
            result, timing = pack(command, target)
            sample[command].append(timing)
            if repeat == 0:
                target.rename(v2 if command == "pack-v2" else v4)
            else:
                assert sha(target) == sha(v2 if command == "pack-v2" else v4)
                target.unlink()
    assert v4.stat().st_size - v2.stat().st_size == 18
    stage.chmod(EXPECTED_MODE)

    def rejects_pack(label):
        rejected = root / f"rejected-{label}.side"
        process = subprocess.run([args.tool, "pack-v4", archive, stages, oracle, rejected],
                                 capture_output=True, timeout=30)
        assert process.returncode and not rejected.exists()

    os.setxattr(stage, "user.unsupported-test", b"retain native")
    rejects_pack("xattr")
    os.removexattr(stage, "user.unsupported-test")
    stage.chmod(0o4640)
    rejects_pack("special-mode")
    stage.chmod(0o000)
    rejects_pack("missing-owner-read")
    stage.chmod(EXPECTED_MODE)
    os.utime(stage, ns=(EXACT_MTIME, -123456789))
    rejects_pack("pre-epoch")
    os.utime(stage, ns=(EXACT_MTIME, EXACT_MTIME))
    hard = root / "hardlink"
    os.link(stage, hard)
    rejects_pack("hardlink")
    hard.unlink()
    retained = stage.with_name("kept")
    stage.rename(retained)
    stage.symlink_to(retained.name)
    rejects_pack("symlink")
    stage.unlink()
    retained.rename(stage)

    restored = root / "restored"
    capacity.command(args.tool, "verify-restore", archive, v4, stages, oracle, restored)
    materialized = restored / f"tree-00/{compact}"
    no_xattrs(materialized)
    actual = materialized.stat()
    assert actual.st_mtime_ns == EXACT_MTIME and stat.S_IMODE(actual.st_mode) == EXPECTED_MODE

    for label, offset, replacement in (
        ("wrong-uid", 98, (os.geteuid() + 1).to_bytes(4, "little")),
        ("wrong-gid", 102, (os.getegid() + 1).to_bytes(4, "little")),
        ("invalid-mode", 96, (0o4640).to_bytes(2, "little")),
        ("invalid-time", 106, (2**64 - 1).to_bytes(8, "little")),
    ):
        altered = bytearray(v4.read_bytes()[:-32])
        altered[offset:offset + len(replacement)] = replacement
        side = root / f"{label}.side"
        side.write_bytes(altered + hashlib.sha256(altered).digest())
        failed = subprocess.run([args.tool, "restore", archive, side, root / f"out-{label}"],
                                capture_output=True, timeout=30)
        assert failed.returncode and not (root / f"out-{label}").exists()

    legacy = {2: (v2, final)}
    for version, content in (
        (1, bytes([original_bytes[0] ^ 1]) + original_bytes[1:]),
        (3, contents[0]["target/rename-src.bin"]),
    ):
        oracle_for(content)
        stage.write_bytes(content)
        stage.chmod(0o644)
        side = root / f"v{version}.side"
        result, _ = pack("pack", side)
        assert result["sidecar_version"] == version
        legacy[version] = (side, content)
    for version, (side, content) in sorted(legacy.items()):
        with mount(args.mount_binary, archive, root, side) as (lower, endpoint, _):
            path = lower / f"tree-00/{compact}"
            assert read(path) == content and path.stat().st_mtime_ns == 0
            assert prior["attributes"](path) is None
            assert bench["telemetry"](endpoint)["decode_errors"] == 0

    opens = []
    clone = new_layers / "upper-00" / "compact.bin"
    for iteration in range(2):
        with mount(args.mount_binary, archive, root, v4) as (lower, endpoint, mount_wall):
            exposed = lower / f"tree-00/{compact}"
            unrelated = lower / "tree-00/target/rename-src.bin"
            assert prior["attributes"](unrelated) is None
            no_xattrs(exposed)
            assert sha(exposed) == hashlib.sha256(final).hexdigest()
            assert exposed.stat().st_mtime_ns == EXACT_MTIME
            assert stat.S_IMODE(exposed.stat().st_mode) == EXPECTED_MODE
            if iteration == 0:
                parent = clone.parent.stat()
                clone.unlink()
                os.utime(clone.parent, ns=(parent.st_atime_ns, parent.st_mtime_ns))
            with capacity.connect(new_layers, new_trees, lower):
                path = new_trees[0] / compact
                new_fields = observations(path, capacity.command)
                no_xattrs(path)
                for tree, reference in zip(new_trees, expected_views):
                    check_equal(inspect(tree / "target", sha), reference)
                prior["check_view"](new_trees, contents, recorded)
                assert prior["git_check"](capacity, new_trees) == 2
                stats = bench["telemetry"](endpoint)
                assert stats["decode_errors"] == 0
            opens.append(dict(fuse_ready_s=mount_wall, verified_paths=sum(len(x[0]) for x in expected_views),
                              git_worktrees_verified=2, telemetry=stats))
    with mount(args.base_mount, archive, root) as (lower, _, _):
        with capacity.connect(old_layers, old_trees, lower):
            for tree, reference in zip(old_trees, expected_views):
                check_equal(inspect(tree / "target", sha), reference)
    assert not os.path.ismount(lower)
    assert all(not os.path.ismount(tree / "target") for tree in old_trees + new_trees)
    assert sha(archive) == archive_sha

    return dict(state="complete", v1_v2_v3_ordinary_reads_verified=sorted(legacy),
                v4_full_views=opens, old_generation_unchanged=True, native_materialization_checked=True,
                exact_mtime_ns=EXACT_MTIME, exact_mode=oct(EXPECTED_MODE),
                uid_gid_equal=True, bytes_links_modes_and_xattrs_equal_for_retained_paths=True,
                per_checkpoint_other_fields={field: old_fields[field] == new_fields[field]
                                             for field in old_fields},
                old_birthtime_reported=old_fields["birthtime"] != "-",
                candidate_birthtime_reported=new_fields["birthtime"] != "-",
                xattr_absent_enodata_and_list_empty=True, actual_one_sided_count=len(recorded),
                rejected_inputs=["xattr", "special mode", "owner unreadable", "pre-epoch mtime",
                                 "hardlink", "symlink"],
                rejected_rebound_fields=["UID", "GID", "permission bits", "mtime upper bound"],
                storage=dict(v2=v2.stat().st_size, v4=v4.stat().st_size, extra_bytes_per_entry=18,
                             v2_allocated=v2.stat().st_blocks * 512, v4_allocated=v4.stat().st_blocks * 512),
                median_pack_wall_s={k: statistics.median(x["wall_s"] for x in values)
                                    for k, values in sample.items()},
                pack_process_samples=sample, mounts_closed=True,
                archive_sha256=archive_sha, v2_sha256=sha(v2), v4_sha256=sha(v4))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "base-packer", "base-mount", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new output")
    current = os.readlink("/proc/self/ns/mnt")
    parent = os.environ.get("ANTON_PATH_METADATA_PARENT_NS")
    if parent is None:
        env = os.environ | {"ANTON_PATH_METADATA_PARENT_NS": current}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert parent != current
    for name in list(os.environ):
        if name.startswith("GIT_"):
            del os.environ[name]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    prior = runpy.run_path(str(HERE.parent / "probe.py"))
    bench = runpy.run_path(str(HERE.parents[1] / "recorded-resizes" / "compare.py"))
    sha = bench["sha"]
    assert sha(args.inventory) == bench["INVENTORY"]
    groups = json.loads(args.inventory.read_bytes())["groups"]
    with tempfile.TemporaryDirectory(prefix="metadata-", dir=args.scratch) as temp:
        result = run(args, Path(temp), prior, bench, groups)
    assert not Path(temp).exists() and sha(args.inventory) == bench["INVENTORY"]
    result.update(scratch_removed=True, kernel=os.uname().release,
                  filesystem=bench["capacity"].command("findmnt", "-T", args.scratch, "-no", "FSTYPE"),
                  inventory_sha256=bench["INVENTORY"], runner_sha256=sha(Path(__file__)),
                  binary_sha256={k: sha(getattr(args, k))
                                 for k in ("base_packer", "base_mount", "tool", "mount_binary")})
    with args.output.open("x") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")


if __name__ == "__main__":
    main()
