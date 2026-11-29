"""Measure an OverlayFS copy-up and checkpoint of byte-identical Cargo files."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
JOINED = runpy.run_path(str(HERE.parent / "verify.py"))
CHUNKS = HERE.parents[1]
read_json = JOINED["read_json"]
write_json = JOINED["write_json"]
digest = JOINED["digest"]
assert_meta = JOINED["assert_meta"]
allocation = JOINED["allocation"]

MIB = 1 << 20
EPOCH_NS = 1_735_460_000_789_001_003


def select(source):
    groups = []
    workload = {}
    for index, group in enumerate(source["groups"][:2]):
        chosen = {}
        for suffix, target in ((".rlib", 6 * MIB), (".rmeta", 2 * MIB), (".rmeta", MIB // 8)):
            eligible = (
                (abs(spec["bytes"] - target), name, spec)
                for name, spec in group["files"].items()
                if name.endswith(suffix) and name not in chosen and "/deps/" in name
            )
            _, name, spec = min(eligible)
            chosen[name] = spec
            if target >= MIB:
                workload[f"tree-{index:02}/{name}"] = "mtime-only" if suffix == ".rmeta" else "mode-only"
        groups.append(dict(root=group["root"], files=chosen))
    return dict(groups=groups), workload


def checked(path, spec, meta):
    info = assert_meta(path, meta, is_file=True)
    assert info.st_size == spec["bytes"]
    assert digest(path) == spec["sha256"]


def native_path(layers, name):
    tree, relative = name.split("/", 1)
    return layers / tree.replace("tree-", "upper-", 1) / Path(relative).relative_to("target")


def totals(paths):
    result = dict(files=0, logical_bytes=0, allocated_bytes=0)
    for path in paths:
        row = allocation(path)
        result["files"] += 1
        for key, value in row.items():
            result[key] += value
    return result


def native_totals(layers, edits):
    current = list(p for p in layers.glob("upper-*/**/*") if p.is_file())
    assert set(current) == {native_path(layers, name) for name in edits}
    return totals(current)


def verify_mount_inputs(capacity, lower, store, trees, entries, expected, dirs, socket):
    for name, spec in entries.items():
        checked(lower / name, spec, expected[name])
        checked(store / name, spec, expected[name])
    nested = sum(len(Path(name).parts) > 2 for name in dirs)
    for name, meta in dirs.items():
        assert_meta(lower / name, meta, is_file=False)
        if len(Path(name).parts) > 2:
            assert_meta(store / name, meta, is_file=False)
    for tree in trees:
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == ""
    counters = JOINED["telemetry"](socket)
    assert counters["decode_errors"] == 0
    return dict(files_and_hashes_each_view=len(entries), direct_dirs=len(dirs), merged_dirs=nested,
                worktrees=len(trees), fuse=counters)


def negative_controls(tool, archive, layers, entries, workload, root):
    # Isolate both controls from the measured native allocation.
    name = next(iter(workload))
    spec = entries[name]
    test_layer = root / "negative-layers"
    target = native_path(test_layer, name)
    target.parent.mkdir(parents=True)
    shutil.copyfile(native_path(layers, name), target)
    target.chmod(0o644)
    manifest = root / "negative.json"
    write_json(manifest, [dict(path=name, before=spec["sha256"], after=spec["sha256"], bytes=spec["bytes"])])
    checks = {}
    for label, command, match in (("legacy_requires_changed_content", "pack", "expected actual mutation"),
                                  ("unchanged_digest_rejects_changed_bytes", "pack-metadata",
                                   "unexpected edited content")):
        if command == "pack-metadata":
            with target.open("r+b") as stream:
                before = stream.read(1)
                stream.seek(0)
                stream.write(bytes([before[0] ^ 1]))
            assert digest(target) != spec["sha256"]
        out = root / f"{label}.side"
        process = subprocess.run([tool, command, archive, test_layer, manifest, out],
                                 capture_output=True, text=True, timeout=30)
        assert process.returncode != 0 and match in process.stderr, process.stderr
        assert not out.exists()
        checks[label] = dict(exit_code=process.returncode, expected_diagnostic=match, output_absent=True)
    shutil.rmtree(test_layer)
    return checks


def inside(root, tool, binary):
    bench = runpy.run_path(str(CHUNKS / "recorded-resizes" / "compare.py"))
    capacity = bench["capacity"]
    capacity.command("mount", "--make-rprivate", "/")
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    assert (os.geteuid(), os.getegid()) == (0, 0)

    archive = root / "fixture.anton"
    sidecar = root / "base.side"
    inventory = read_json(root / "fixture.json")
    workload = read_json(root / "workload.json")
    base = read_json(root / "base-oracle.json")
    original = {name: tuple(meta) for name, meta in base["files"].items()}
    edits = dict(original)
    entries = {f"tree-{i:02}/{name}": spec
               for i, group in enumerate(inventory["groups"])
               for name, spec in group["files"].items()}
    size = sum(entries[name]["bytes"] for name in workload)
    assert len(workload) == 4 and 12 * MIB <= size <= 40 * MIB, size

    lower = root / "lower"
    lower.mkdir()
    socket = root / "checkpoint.sock"
    store = root / "worktrees"
    store.mkdir()
    layers = store / "layers"
    layers.mkdir()
    trees = capacity.make_trees(store, inventory["groups"])
    write_json(root / "changes.json", [])
    clean, seed_pack = JOINED["pack"](tool, "pack", archive, layers, root, "seed.side")
    assert seed_pack["files"] == 0
    args = ("--base-metadata", sidecar)
    with JOINED["mount_lower"](capacity, binary, archive, clean, lower, socket, extra_args=args) as ready:
        with capacity.connect(layers, trees, lower):
            initial = verify_mount_inputs(capacity, lower, store, trees, entries, original, base["dirs"], socket)
            initial["fuse_ready_ms"] = ready
            before = native_totals(layers, [])
            manifest = []
            for ordinal, (name, operation) in enumerate(workload.items()):
                file = store / name
                mode, mtime = original[name]
                if operation == "mtime-only":
                    changed = (mode, EPOCH_NS + ordinal)
                    assert changed[1] != mtime
                    os.utime(file, ns=(mtime, changed[1]))
                else:
                    assert operation == "mode-only"
                    wanted = 0o640 if ordinal == 0 else 0o750
                    changed = (wanted if mode != wanted else wanted ^ 0o010, mtime)
                    assert changed[0] != mode
                    file.chmod(changed[0])
                edits[name] = changed
                spec = entries[name]
                checked(file, spec, changed)
                checked(lower / name, spec, original[name])
                manifest.append(dict(path=name, before=spec["sha256"],
                                     after=spec["sha256"], bytes=spec["bytes"]))
    assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)

    native = native_totals(layers, workload)
    assert native["logical_bytes"] == size and native["allocated_bytes"] >= size
    for name in workload:
        checked(native_path(layers, name), entries[name], edits[name])
    guards = negative_controls(tool, archive, layers, entries, workload, root)

    (root / "changes.json").unlink()
    write_json(root / "changes.json", manifest)
    checkpoint, packed = JOINED["pack"](tool, "pack-metadata", archive, layers, root, "touched.side")
    assert packed["sidecar_version"] == 4 and packed["files"] == packed["metadata_only_files"] == len(workload)
    assert packed["compared_logical_bytes"] == size and packed["recipe_pieces"] == len(workload)
    assert packed["peer_files"] == packed["stored_changed_bytes"] == 0
    assert native_totals(layers, workload) == native
    overlap = totals([checkpoint, *(native_path(layers, name) for name in workload)])

    staging = root / "verified-restore"
    result = subprocess.check_output([tool, "verify-restore", archive, checkpoint, layers,
                                      root / "changes.json", staging], text=True, timeout=90)
    verification = json.loads(result)
    assert verification["edited_files_restored"] == len(workload) and verification["files_verified"] == len(entries)
    for name in workload:
        checked(staging / name, entries[name], edits[name])
    staged = totals(staging / name for name in workload)
    verification_overlap = totals([checkpoint, *(native_path(layers, name) for name in workload),
                                   *(staging / name for name in workload)])
    shutil.rmtree(staging)
    shutil.rmtree(layers)
    assert not staging.exists() and not layers.exists()
    layers.mkdir()

    reopened = []
    for _ in range(2):
        socket.unlink(missing_ok=True)
        with JOINED["mount_lower"](capacity, binary, archive, checkpoint, lower, socket, extra_args=args) as ready:
            with capacity.connect(layers, trees, lower):
                checked_views = verify_mount_inputs(capacity, lower, store, trees, entries,
                                                     edits, base["dirs"], socket)
                checked_views["fuse_ready_ms"] = ready
                checked_views["native_allocation"] = native_totals(layers, [])
                reopened.append(checked_views)
        assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)
    assert digest(checkpoint) == packed["sha256"]
    mode_rows = {edits[name][0] for name, operation in workload.items() if operation == "mode-only"}
    times = {edits[name][1] for name, operation in workload.items() if operation == "mtime-only"}
    assert len(mode_rows) == len(times) == 2
    print(json.dumps(dict(initial=initial, original_uppers=before, after_touch_and_chmod=native,
                          operation_counts=Counter(workload.values()),
                          edited_suffix_counts=Counter(Path(name).suffix for name in workload),
                          distinct_new_modes=len(mode_rows), distinct_new_mtimes=len(times),
                          checkpoint=packed, retained_uppers_plus_checkpoint=overlap,
                          verify_restore=verification, restored_native_staging=staged,
                          native_uppers_plus_checkpoint_plus_restore=verification_overlap,
                          native_uppers_and_staging_retired_before_mount=True, reopened=reopened,
                          clean_unmounts=True, guard_results=guards)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "packer", "tool", "binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new output")
    with tempfile.TemporaryDirectory(prefix="anton-touch-", dir=args.scratch) as temp:
        root = Path(temp)
        inventory, workload = select(read_json(args.inventory))
        write_json(root / "fixture.json", inventory)
        write_json(root / "workload.json", workload)
        archive = root / "fixture.anton"
        packed = subprocess.check_output([args.packer, "pack", root / "fixture.json", archive,
                                          "gear", "4096", "12", "0", "true"], text=True, timeout=90)
        assert json.loads(packed)["files"] == 6
        coverage, archive_sha = JOINED["base_capture"](inventory, archive, root)
        base_sidecar_sha = digest(root / "base.side")
        out = subprocess.check_output(["unshare", "-Urnm", "--", sys.executable, "-B", __file__,
                                       "--inside", root, args.tool, args.binary], text=True, timeout=360)
        assert digest(archive) == archive_sha and digest(root / "base.side") == base_sidecar_sha
        report = json.loads(out) | dict(archive_sha256=archive_sha, base_sidecar_sha256=base_sidecar_sha,
                                       fixture_archive=allocation(archive), base_capture=coverage)
    assert not Path(temp).exists()
    fs_kind = subprocess.check_output(["findmnt", "-nT", args.scratch, "-o", "FSTYPE"],
                                      text=True, timeout=5).strip()
    report.update(state="complete", scratch_filesystem=fs_kind, scratch_removed=True,
                  source_inventory_sha256=digest(args.inventory), runner_sha256=digest(Path(__file__)),
                  shared_runner_sha256=digest(HERE.parent / "verify.py"),
                  packer_sha256=digest(args.packer), binary_sha256=digest(args.binary),
                  tool_sha256=digest(args.tool), kernel=os.uname().release)
    write_json(args.output, report)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--inside":
        inside(*(Path(value) for value in sys.argv[2:]))
    else:
        main()
