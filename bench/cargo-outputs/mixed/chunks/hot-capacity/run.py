"""Measure ordinary and reflinked native hot files alongside a recorded checkpoint."""

import argparse
from collections import Counter
import errno
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parent
SIDECAR = "1780c4a40fcaaaaac1081e14c5b35831cd269c4b70f92d5f73ea89065c085ac5"
CONTAINER = "sha256:e67eeead736ff7bbe258ef088bff683635c561b1fcfefad0806c1df4ab49ce0e"


def fields(path):
    info = path.stat()
    return dict(mode=oct(stat.S_IMODE(info.st_mode)), uid=info.st_uid, gid=info.st_gid,
                size=info.st_size, mtime_ns=info.st_mtime_ns)


def xattrs(path):
    try:
        return sorted(os.listxattr(path))
    except OSError as exc:
        if exc.errno != errno.ENOTSUP:
            raise
        return None


def stage(source, target, visible, open_source):
    start = time.monotonic()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open_source(source) as original, target.open("xb") as output:
        shutil.copyfileobj(original, output, 1 << 20)
        output.flush()
        if (target.stat().st_uid, target.stat().st_gid) != (visible["uid"], visible["gid"]):
            os.fchown(output.fileno(), visible["uid"], visible["gid"])
        os.fchmod(output.fileno(), int(visible["mode"], 8))
        os.utime(target, ns=(0, visible["mtime_ns"]))
        os.fsync(output.fileno())
    return time.monotonic() - start


def image_create(capacity, store, image):
    with image.open("xb") as output:
        output.truncate(5 << 30)
    capacity.command("mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup",
                     "--compress", "zstd:3", "-r", store, image)


def block_groups(capacity, image):
    tree = capacity.command("btrfs", "inspect-internal", "dump-tree", "--noscan",
                            "-t", "block-group", image)
    totals = Counter()
    pattern = r"block group used (\d+) chunk_objectid \d+ flags (DATA|SYSTEM|METADATA)\|(\w+)"
    for used, kind, profile in re.findall(pattern, tree):
        assert profile == ("single" if kind == "DATA" else "DUP")
        totals[kind] += int(used) * (1 if profile == "single" else 2)
    assert set(totals) == {"DATA", "SYSTEM", "METADATA"}
    return dict(physical_used_bytes=sum(totals.values()), **totals)


def cloned_extents(capacity, image):
    tree = capacity.command("btrfs", "inspect-internal", "dump-tree", "--noscan",
                            "-t", "extent", image)
    pattern = r"key \(\d+ EXTENT_ITEM (\d+)\)[^\n]*\n\s*refs 4 gen \d+ flags DATA"
    sizes = [int(value) for value in re.findall(pattern, tree)]
    assert sizes
    return dict(extents_with_four_data_references=len(sizes), physical_data_bytes=sum(sizes))


def prepare(args, root, bench, capacity):
    groups = json.loads(args.inventory.read_bytes())["groups"]
    sha = bench["sha"]
    assert sha(args.archive) == bench["BASE"] and sha(args.inventory) == bench["INVENTORY"]
    rows, changes, donors, _, _ = bench["selection"](groups)
    assert (len(rows), len(changes), len(groups)) == (1480, 155, 12)
    compiler = json.loads(args.compiler_result.read_bytes())["selected_artifact"]
    selected = [row for row in rows if row[2]["sha256"] == compiler["sha256"]]
    assert len(selected) == 4 and all(row[1] == compiler["path"] and row[2]["bytes"] == compiler["bytes"]
                                      for row in selected)
    assert selected[0][0] == compiler["tree"]

    staging, store, native, copy_probe = (root / name for name in ("replay", "store", "native", "source-probe"))
    for directory in (staging, store, native, copy_probe):
        directory.mkdir()
    replay_trees = capacity.make_trees(staging, groups)
    replay_layers = staging / "layers"
    replay_layers.mkdir()
    metadata = runpy.run_path(str(CHUNKS / "path-changes/metadata/verify_peers.py"))
    with bench["mount"](args.base_mount, args.archive, root) as (lower, _, _):
        with capacity.connect(replay_layers, replay_trees, lower):
            bench["write_resizes"](replay_trees, rows, donors)
            for ordinal, (index, relative) in enumerate(donors):
                timestamp = metadata["EPOCH_NS"] + (ordinal + 1) * 999983
                os.utime(replay_trees[index] / relative, ns=(timestamp, timestamp))
    archive = bench["copy_archive"](args.archive, store)
    sidecar = store / "changes.side"
    pack = metadata["pack"](args, bench, "pack-metadata", archive, replay_layers, root, changes, sidecar)
    assert pack["peer_files"] == 155 and pack["sha256"] == SIDECAR
    shutil.rmtree(staging)

    trees = capacity.make_trees(store, groups)
    layers = store / "layers"
    layers.mkdir()
    timings, paths, snapshots, by_path = [], [], {}, {}
    with bench["mount"](args.mount_binary, archive, root, sidecar) as (lower, endpoint, _):
        with capacity.connect(layers, trees, lower):
            for ordinal, (index, relative, record, source) in enumerate(selected):
                relative = Path(relative)
                fixture_path = Path("layers") / f"upper-{index:02}" / relative.relative_to("target")
                visible = trees[index] / relative
                expected = fields(visible)
                lower_xattrs = xattrs(visible)
                assert lower_xattrs in (None, []) and expected["size"] == record["bytes"]
                observed = {}
                for method in (("archive_extract", "source_copy") if ordinal % 2 == 0
                               else ("source_copy", "archive_extract")):
                    if method == "archive_extract":
                        target = native / fixture_path
                        observed[method] = stage(visible, target, expected, lambda p: p.open("rb"))
                    else:
                        target = copy_probe / fixture_path
                        observed[method] = stage(source, target, expected, bench["read_input"])
                    assert fields(target) == expected and sha(target) == record["sha256"]
                    assert xattrs(target) == []
                paths.append(fixture_path.as_posix())
                timings.append(dict(tree=index, ordered_wall_s=observed))
                by_path[fixture_path] = dict(tree=index, relative=relative, expected=expected,
                                             lower_xattrs=lower_xattrs)
            snapshots["unpromoted"] = dict(paths=bench["files_check"](rows, trees),
                                           worktrees=bench["checkout_check"](trees))
            fuse = bench["telemetry"](endpoint)
            assert fuse["decode_errors"] == 0
    shutil.rmtree(copy_probe)
    for name, count in (("unpromoted", 0), ("one_native", 1), ("four_native_copies", 4)):
        if count:
            for path in paths[:count]:
                dest = store / path
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(native / path, dest)
            with bench["mount"](args.mount_binary, archive, root, sidecar) as (lower, endpoint, _):
                with capacity.connect(layers, trees, lower):
                    observed_xattrs = {}
                    for path, item in by_path.items():
                        visible = trees[item["tree"]] / item["relative"]
                        assert fields(visible) == item["expected"]
                        assert sha(visible) == compiler["sha256"]
                        attrs = xattrs(visible)
                        assert attrs == ([] if path.as_posix() in paths[:count] else item["lower_xattrs"])
                        observed_xattrs[path.as_posix()] = attrs
                    snapshots[name] = dict(paths=bench["files_check"](rows, trees),
                                           worktrees=bench["checkout_check"](trees),
                                           selected_visible_xattrs=observed_xattrs)
                    assert bench["telemetry"](endpoint)["decode_errors"] == 0
        assert bench["layer_usage"](store, trees)["upper_regular_files"] == count
        image_create(capacity, store, root / f"{name}.btrfs")
    assert all(not os.path.ismount(tree / "target") for tree in trees)
    (root / "prepared.json").write_text(json.dumps(dict(
        selected=compiler, paths=paths, source_and_archive_timings=timings,
        verified=snapshots, checkpoint=pack, fuse_decode_errors=fuse["decode_errors"],
        visible_metadata=[dict(path=path.as_posix(), lower_xattrs=item["lower_xattrs"],
                               **item["expected"]) for path, item in by_path.items()]), indent=2))


def mount_image(capacity, root, mode, paths):
    expression = r"""
      image="/fixture/$1.btrfs"
      mode=$1
      shift
      mkdir /volume
      mount -t btrfs -o loop,compress=zstd:3 "$image" /volume
      trap 'umount /volume' EXIT
      first=$1
      for relative; do
        src=/fixture/native/$relative
        dest=/volume/$relative
        case "$mode" in
          unpromoted_mounted) test ! -e "$dest"; continue ;;
          one_native_mounted) test "$relative" = "$first" || continue ;;
        esac
        mkdir -p "$(dirname "$dest")"
        if test "$mode" = four_native_reflinks -a "$relative" != "$first"; then
          cp --archive --reflink=always "/volume/$first" "$dest"
          touch --reference="$src" "$dest"
        else
          cp --archive --reflink=never "$src" "$dest"
        fi
        sync -f "$dest"
        src_stat=$(stat -c '%a %u %g %s %y' "$src")
        test "$src_stat" = "$(stat -c '%a %u %g %s %y' "$dest")"
        hash=$(sha256sum "$dest")
        printf '%s|%s|%s\n' "$relative" "${hash%% *}" "$src_stat"
      done
      sync -f /volume
    """
    rows = capacity.command("docker", "run", "--pull", "never", "--rm", "--network", "none",
                            "--privileged", "--mount", f"type=bind,src={root},dst=/fixture",
                            CONTAINER, "sh", "-ec", expression, "hot-capacity", mode, *paths)
    return [dict(path=path, sha256=sha, visible_metadata=metadata)
            for path, sha, metadata in (line.split("|") for line in rows.splitlines())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "base-mount", "mount-binary", "tool", "compiler-result", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve())
    parser.add_argument("--prepare-root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    bench = runpy.run_path(str(CHUNKS / "recorded-resizes/compare.py"))
    capacity = bench["capacity"]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    if args.prepare_root:
        prepare(args, args.prepare_root, bench, capacity)
        return
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="hot-rlib-", dir=args.scratch) as temp:
        root = Path(temp)
        capacity.command("unshare", "-Urnm", "--propagation", "private", "--", sys.executable,
                         "-B", *sys.argv, "--prepare-root", root)
        report = json.loads((root / "prepared.json").read_bytes())
        report["offline"] = {name: block_groups(capacity, root / f"{name}.btrfs")
                             for name in ("unpromoted", "one_native", "four_native_copies")}
        report["kernel_mounted"] = {}
        for name, count in (("unpromoted_mounted", 0), ("one_native_mounted", 1),
                            ("four_native_copies_mounted", 4), ("four_native_reflinks", 4)):
            image = root / f"{name}.btrfs"
            capacity.command("cp", "--reflink=never", "--sparse=always", root / "unpromoted.btrfs", image)
            records = mount_image(capacity, root, name, report["paths"])
            assert len(records) == count and all(record["sha256"] == report["selected"]["sha256"]
                                                 for record in records)
            report["kernel_mounted"][name] = dict(block_groups(capacity, image), hot_paths=records)
        sharing = cloned_extents(capacity, image)
        mounted = report["kernel_mounted"]
        assert sharing["physical_data_bytes"] == mounted["four_native_reflinks"]["DATA"] - mounted["unpromoted_mounted"]["DATA"]
        report["reflink_extents"] = sharing
    report.update(state="complete", scratch_removed=not root.exists(), kernel=os.uname().release,
                  btrfs=capacity.command("btrfs", "--version").splitlines()[0],
                  docker_image=CONTAINER, runner_sha256=bench["sha"](Path(__file__)),
                  input_sha256={name: bench["sha"](getattr(args, name)) for name in
                                ("archive", "inventory", "base_mount", "mount_binary", "tool", "compiler_result")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
