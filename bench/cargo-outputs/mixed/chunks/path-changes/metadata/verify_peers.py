"""Compare native mounted peer reuse with and without edited-file metadata."""

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
EPOCH_NS = 1_700_000_000_000_000_000


def fields(path):
    info = path.stat()
    return dict(mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid,
                mtime_ns=info.st_mtime_ns, size=info.st_size)


def check_path(path, expected, sha, metadata):
    before = fields(path)
    assert sha(path) == expected["after"]
    assert before["size"] == expected["size"]
    if metadata:
        assert before == {key: value for key, value in expected.items() if key != "after"}
        assert os.listxattr(path) == []
        try:
            os.getxattr(path, "user.absent")
        except OSError as error:
            assert error.errno == errno.ENODATA
        else:
            raise AssertionError("absent xattr unexpectedly exists")
    else:
        assert before["mtime_ns"] == 0


def verify_tree(args, bench, archive, root, store, trees, sidecar, rows, expected, metadata):
    capacity, sha = bench["capacity"], bench["sha"]
    layers = store / "layers"
    layers.mkdir(exist_ok=True)
    with bench["mount"](args.mount_binary, archive, root, sidecar) as (lower, endpoint, ready):
        start = time.monotonic()
        with capacity.connect(layers, trees, lower):
            attached = time.monotonic() - start
            count, reads = bench["timed"](lambda: bench["files_check"](rows, trees))
            for (index, relative), record in expected.items():
                check_path(trees[index] / relative, record, sha, metadata)
            assert bench["checkout_check"](trees) == len(trees)
            stats = bench["telemetry"](endpoint)
            assert stats["decode_errors"] == 0
    assert all(not os.path.ismount(tree / "target") for tree in trees)
    assert not os.path.ismount(lower)
    return dict(verified_paths=count, verified_mode_uid_gid_mtime_size_hash=len(expected) if metadata else 0,
                verified_legacy_zero_mtime=0 if metadata else len(expected), fuse=stats,
                git_worktrees=len(trees), fuse_ready_s=ready, overlay_attach_s=attached,
                read_all_hash_and_size=reads)


def pack(args, bench, command, archive, layers, root, changes, result):
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(changes))
    raw, time_measured = bench["timed"](lambda: bench["capacity"].command(
        args.tool, command, archive, layers, manifest, result), children=True)
    return json.loads(raw) | dict(process=time_measured, sha256=bench["sha"](result))


def mixed_check(args, bench, archive, groups, root, originals, paths, changes, expected):
    capacity, sha = bench["capacity"], bench["sha"]
    stage = root / "mixed-staging"
    stage.mkdir()
    left, right = list(paths)[:2]
    selected = {}
    mutable_changes = []
    for index, (key, change) in enumerate(zip((left, right), changes[:2])):
        tree, relative = key
        tail = Path(relative).relative_to("target")
        target = stage / f"upper-{tree:02}" / tail
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(originals / f"upper-{tree:02}" / tail, target)
        assert sha(target) == expected[key]["after"]
        if index == 0:
            with target.open("ab") as handle:
                handle.write(hashlib.shake_256(b"V5 mixed novel growth").digest(4096))
            os.utime(target, ns=(EPOCH_NS, EPOCH_NS + 911))
        selected[key] = fields(target) | dict(after=sha(target))
        mutable_changes.append(change | dict(after=sha(target), after_bytes=target.stat().st_size))
        if index == 0:
            alone = root / "all-novel.side"
            forced = root / "all-novel-forced.side"
            a = pack(args, bench, "pack-metadata", archive, stage, root, mutable_changes, alone)
            b = pack(args, bench, "pack-v4", archive, stage, root, mutable_changes, forced)
            assert a["sidecar_version"] == b["sidecar_version"] == 4 and a["sha256"] == b["sha256"]

    result = root / "mixed.side"
    mixed = pack(args, bench, "pack-metadata", archive, stage, root, mutable_changes, result)
    assert mixed["sidecar_version"] == 5 and mixed["peer_files"] == 1 and mixed["recipe_pieces"] > 0
    assert mutable_changes[0]["after"] not in {r["sha256"] for g in groups for r in g["files"].values()}
    store = root / "mixed-trees"
    store.mkdir()
    layers = store / "layers"
    layers.mkdir()
    trees = capacity.make_trees(store, groups)
    with bench["mount"](args.mount_binary, archive, root, result) as (lower, socket, _):
        with capacity.connect(layers, trees, lower):
            for (i, relative), record in selected.items():
                check_path(trees[i] / relative, record, sha, True)
            assert bench["telemetry"](socket)["decode_errors"] == 0
    assert all(not os.path.ismount(t / "target") for t in trees)
    return dict(mixed_pack=mixed, all_novel_pack=a, all_novel_matches_forced_v4=True,
                mixed_paths_verified=len(selected), unmounted=True)


def trial(args, bench, groups, root):
    capacity, sha = bench["capacity"], bench["sha"]
    rows, changes, donors, _, directions = bench["selection"](groups)
    assert len(changes) == 155 and len(rows) == 1480
    staging = root / "original"
    staging.mkdir()
    layers = staging / "layers"
    layers.mkdir()
    trees = capacity.make_trees(staging, groups)
    expected = {}
    with bench["mount"](args.base_mount, args.archive, root) as (lower, _, _):
        with capacity.connect(layers, trees, lower):
            bench["write_resizes"](trees, rows, donors)
            for ordinal, (i, relative) in enumerate(donors):
                path = trees[i] / relative
                timestamp = EPOCH_NS + (ordinal + 1) * 999983
                os.utime(path, ns=(timestamp, timestamp))
                assert os.listxattr(path) == []
                expected[i, relative] = fields(path) | dict(after=sha(path))
    assert not os.path.ismount(lower)
    assert all(not os.path.ismount(t / "target") for t in trees)
    for (i, relative), entry in expected.items():
        native = layers / f"upper-{i:02}" / Path(relative).relative_to("target")
        assert fields(native) == {key: value for key, value in entry.items() if key != "after"}
        assert sha(native) == entry["after"]
    original_storage = bench["layer_usage"](staging, trees)

    results = {}
    for command, version in (("pack", 3), ("pack-metadata", 5)):
        store = root / f"v{version}"
        store.mkdir()
        archive = bench["copy_archive"](args.archive, store)
        sidecar = store / "changes.side"
        report = pack(args, bench, command, archive, layers, root, changes, sidecar)
        assert report["sidecar_version"] == version and report["peer_files"] == len(changes)
        view = capacity.make_trees(store, groups)
        attached = verify_tree(args, bench, archive, root, store, view, sidecar, rows, expected, version == 5)
        assert attached["verified_paths"] == len(rows)
        allocations = bench["allocation"](store, root)
        assert bench["layer_usage"](store, view)["upper_regular_files"] == 0
        results[f"v{version}"] = dict(pack=report, attached=attached, capacity=allocations,
                                      sidecar_bytes=sidecar.stat().st_size)
        if version == 5:
            results["v5"]["reopened"] = verify_tree(
                args, bench, archive, root, store, view, sidecar, rows, expected, True)
        assert sha(archive) == bench["BASE"] and sha(sidecar) == report["sha256"]
    difference = results["v5"]["sidecar_bytes"] - results["v3"]["sidecar_bytes"]
    assert difference == 18 * len(changes)
    mixed = mixed_check(args, bench, args.archive, groups, root, layers, donors, changes, expected)
    return dict(state="complete", verified_detached_upper_metadata_match=len(expected),
                recorded_dirs=dict(directions), edit_manifest_sha256=hashlib.sha256(json.dumps(changes).encode()).hexdigest(),
                metadata_manifest_sha256=hashlib.sha256(json.dumps(
                    [(i, rel, record) for (i, rel), record in expected.items()]).encode()).hexdigest(),
                versions=results, metadata_bytes_per_edited_item=18, extra_sidecar_bytes=difference,
                full_upper_before_pack=original_storage, mixed=mixed, mounts_closed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "base-mount", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new output")
    ns = os.readlink("/proc/self/ns/mnt")
    parent = os.environ.get("ANTON_PEER_METADATA_PARENT_NS")
    if parent is None:
        env = os.environ | {"ANTON_PEER_METADATA_PARENT_NS": ns}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert parent != ns
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    bench = runpy.run_path(str(HERE.parents[1] / "recorded-resizes" / "compare.py"))
    sha = bench["sha"]
    assert sha(args.inventory) == bench["INVENTORY"] and sha(args.archive) == bench["BASE"]
    groups = json.loads(args.inventory.read_bytes())["groups"]
    with tempfile.TemporaryDirectory(prefix="peer-md-", dir=args.scratch) as temp:
        report = trial(args, bench, groups, Path(temp))
    assert not Path(temp).exists()
    assert sha(args.inventory) == bench["INVENTORY"] and sha(args.archive) == bench["BASE"]
    report.update(scratch_removed=True, inventory_sha256=bench["INVENTORY"], archive_sha256=bench["BASE"],
                  kernel=os.uname().release, runner_sha256=sha(Path(__file__)),
                  binary_sha256={key: sha(getattr(args, key)) for key in ("base_mount", "tool", "mount_binary")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
