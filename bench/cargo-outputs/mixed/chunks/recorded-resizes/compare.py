"""Compare native and layered storage for replacements recorded at different lengths."""

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import itertools
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile
import time

CHUNKS = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(CHUNKS / "capacity"), str(CHUNKS / "recorded-replacements")]
import compare as capacity
from mount_compare import BASE, INVENTORY, read_input, sha, telemetry


def selection(groups):
    counts = Counter()
    for left, right in itertools.combinations(groups, 2):
        for rel in left["files"].keys() | right["files"].keys():
            a, b = left["files"].get(rel), right["files"].get(rel)
            if a is None or b is None:
                counts["present_in_one_tree"] += 1
            elif a["sha256"] == b["sha256"]:
                counts["unchanged"] += 1
            else:
                key = "changed_length" if a["bytes"] != b["bytes"] else "changed_equal_length"
                counts[key] += 1
    rows, changes, donors = [], [], {}
    directions = Counter()
    for i, group in enumerate(groups):
        for rel, original in sorted(group["files"].items()):
            path = Path(rel)
            assert path.parts[0] == "target" and ".." not in path.parts
            donor = next((j for j, candidate in enumerate(groups)
                          if rel in candidate["files"]
                          and candidate["files"][rel]["bytes"] != original["bytes"]), i)
            final = groups[donor]["files"][rel]
            source = Path(groups[donor]["root"]) / rel
            rows.append((i, rel, final, source))
            if donor == i:
                continue
            changes.append(dict(path=f"tree-{i:02}/{rel}", before=original["sha256"],
                                after=final["sha256"], bytes=original["bytes"],
                                after_bytes=final["bytes"]))
            donors[i, rel] = donor
            sign = "growth" if final["bytes"] > original["bytes"] else "shrink"
            directions[sign] += 1
            directions[sign + "_absolute_delta_bytes"] += abs(final["bytes"] - original["bytes"])
    return rows, changes, donors, counts, directions


def timed(operation, children=False):
    cpu_clock = resource.RUSAGE_CHILDREN if children else resource.RUSAGE_SELF
    before = resource.getrusage(cpu_clock)
    start = time.monotonic()
    result = operation()
    after = resource.getrusage(cpu_clock)
    return result, dict(wall_s=time.monotonic() - start,
                        user_cpu_s=after.ru_utime - before.ru_utime,
                        system_cpu_s=after.ru_stime - before.ru_stime)


@contextmanager
def mount(binary, archive, root, sidecar=None):
    lower = root / "lower"
    lower.mkdir(exist_ok=True)
    endpoint = root / "fuse.sock"
    endpoint.unlink(missing_ok=True)
    extra = [sidecar] if sidecar is not None else []
    with (root / "fuse.log").open("wb") as log:
        start = time.monotonic()
        child = subprocess.Popen([binary, archive, *extra, lower, endpoint, "--no-open"],
                                 stdout=log, stderr=log)
        try:
            until = time.monotonic() + 15
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() > until:
                    raise RuntimeError((root / "fuse.log").read_text())
                time.sleep(0.01)
            yield lower, endpoint, time.monotonic() - start
        finally:
            try:
                if os.path.ismount(lower):
                    capacity.command("umount", lower)
            finally:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
        assert child.returncode == 0


def checkout_check(trees):
    for tree in trees:
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == ""
        (tree / "tracked.txt").write_text("changed\n")
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == "M tracked.txt"
        capacity.command("git", "-C", tree, "restore", "tracked.txt")
        assert capacity.command("git", "-C", tree, "status", "--porcelain=v1") == ""
    return len(trees)


def files_check(rows, trees):
    expected = [set() for _ in trees]
    for i, rel, record, _ in rows:
        path = trees[i] / rel
        assert path.stat().st_size == record["bytes"], (i, "size", rel)
        assert capacity.digest(path) == record["sha256"], (i, "digest", rel)
        expected[i].add(rel)
    for tree, names in zip(trees, expected):
        observed = {p.relative_to(tree).as_posix() for p in (tree / "target").rglob("*") if p.is_file()}
        assert observed == names
    return len(rows)


def isolated_write(trees, rows, donors):
    i, relative = next((i, rel) for i, rel, record, _ in rows if (i, rel) in donors and record["bytes"] > 0)
    neighbor = trees[donors[i, relative]] / relative
    prior = capacity.digest(neighbor)
    path = trees[i] / relative
    with path.open("r+b") as file:
        original = file.read(1)
        changed = bytes([original[0] ^ 1])
        file.seek(0)
        file.write(changed)
        file.flush()
        os.fsync(file.fileno())
    with path.open("rb") as verify:
        assert verify.read(1) == changed
    assert capacity.digest(neighbor) == prior
    return path, changed, neighbor, prior


def write_resizes(trees, rows, donors):
    for i, rel, _, source in rows:
        if (i, rel) in donors:
            with read_input(source) as src, (trees[i] / rel).open("wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)


def roundtrip(binary, archive, root, store, trees, rows, donors, side=None, stage=False):
    layers = store / "layers"
    layers.mkdir(exist_ok=True)
    with mount(binary, archive, root, side) as (lower, endpoint, ready):
        started = time.monotonic()
        with capacity.connect(layers, trees, lower):
            attach = time.monotonic() - started
            result = dict(fuse_ready_s=ready, overlay_attach_s=attach)
            if stage:
                _, result["ordinary_write"] = timed(lambda: write_resizes(trees, rows, donors))
            result["verified_paths"], result["read_all_hash_and_size"] = timed(lambda: files_check(rows, trees))
            result["git_clean_dirty_restore_paths"] = checkout_check(trees)
            result["fuse"] = telemetry(endpoint)
            assert result["fuse"]["decode_errors"] == 0
    assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)
    result["unmounted"] = True
    return result


def allocation(store, root):
    values, timings = timed(lambda: capacity.capacity(store, root), children=True)
    values["image_create_and_measure"] = timings
    return values


def layer_usage(store, trees):
    layers = store / "layers"
    paths = list(layers.glob("upper-*")) + list(layers.glob("upper-*/**/*"))
    files = [p for p in paths if p.is_file()]
    attributes = Counter(key for path in paths for key in os.listxattr(path))
    assert len(list(layers.glob("upper-*"))) == len(list(layers.glob("work-*"))) == len(trees)
    return dict(upper_regular_files=len(files), upper_logical_bytes=sum(p.stat().st_size for p in files),
                upper_dirs=len(trees), work_dirs=len(trees), upper_xattr_counts=attributes)


def copy_archive(source, store):
    archive = store / "artifacts.pack"
    with read_input(source) as src, archive.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    assert sha(archive) == BASE
    return archive


def run(args, root, groups, rows, changes, donors, report, save):
    stock, overlay, checkpoint = (root / name for name in ("stock", "overlay", "checkpoint"))
    for store in (stock, overlay, checkpoint):
        store.mkdir()
    trees = capacity.make_trees(stock, groups)
    native = report["arms"]["native"] = {}
    _, native["native_copy"] = timed(lambda: capacity.copy_inputs(rows, trees))
    native["verified_paths"], native["read_all_hash_and_size"] = timed(lambda: files_check(rows, trees))
    native["git_clean_dirty_restore_paths"] = checkout_check(trees)
    native["capacity"] = allocation(stock, root)
    isolated_write(trees, rows, donors)
    native["isolated_same_path_write"] = True
    save()

    base = copy_archive(args.archive, overlay)
    trees = capacity.make_trees(overlay, groups)
    control = report["arms"]["archive_with_full_uppers"] = roundtrip(
        args.base_mount, base, root, overlay, trees, rows, donors, stage=True)
    control.update(layer_usage(overlay, trees), archive_bytes=base.stat().st_size)
    assert control["upper_regular_files"] == len(changes)
    control["capacity"] = allocation(overlay, root)
    save()

    oracle = root / "expected.json"
    oracle.write_text(json.dumps(changes))
    before = overlay / "layers"
    side = checkpoint / "changes.side"
    old = root / "legacy.side"
    legacy = subprocess.run([args.legacy_tool, "pack", base, before, oracle, old],
                            capture_output=True, text=True, timeout=300)
    assert legacy.returncode != 0 and not old.exists()
    assert "only equal-size file edits supported" in legacy.stderr
    report["old_packer_control"] = dict(returncode=legacy.returncode, emitted_sidecar=False,
                                        reason="only equal-size file edits supported")
    save()
    packed, report["pack_process"] = timed(lambda: subprocess.run(
        [args.tool, args.pack_command, base, before, oracle, side], capture_output=True, text=True, timeout=300),
        children=True)
    if packed.returncode:
        report["pack_rejected"] = dict(returncode=packed.returncode, emitted_sidecar=side.exists())
        print(packed.stderr, file=sys.stderr)
        raise RuntimeError("resize checkpoint pack rejected the full recorded batch")
    report["pack"] = json.loads(packed.stdout)
    assert report["pack"]["files"] == len(changes)
    report["sidecar_sha256"] = sha(side)
    with side.open("rb") as handle:
        report["sidecar_magic"] = handle.read(8).decode("ascii")
    assert sha(base) == BASE
    shutil.rmtree(overlay)
    save()

    archive = copy_archive(args.archive, checkpoint)
    trees = capacity.make_trees(checkpoint, groups)
    arm = report["arms"]["archive_with_checkpoint"] = roundtrip(
        args.mount_binary, archive, root, checkpoint, trees, rows, donors, side)
    arm.update(layer_usage(checkpoint, trees), archive_bytes=archive.stat().st_size,
               sidecar_bytes=side.stat().st_size)
    assert arm["upper_regular_files"] == 0
    arm["capacity"] = allocation(checkpoint, root)
    arm["reopen"] = roundtrip(args.mount_binary, archive, root, checkpoint, trees, rows, donors, side)
    assert layer_usage(checkpoint, trees)["upper_regular_files"] == 0
    with mount(args.mount_binary, archive, root, side) as (lower, _, _):
        with capacity.connect(checkpoint / "layers", trees, lower):
            path, changed, neighbor, prior = isolated_write(trees, rows, donors)
    with mount(args.mount_binary, archive, root, side) as (lower, endpoint, _):
        with capacity.connect(checkpoint / "layers", trees, lower):
            with path.open("rb") as current:
                assert current.read(1) == changed
            assert capacity.digest(neighbor) == prior
            assert telemetry(endpoint)["decode_errors"] == 0
    assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)
    assert sha(side) == report["sidecar_sha256"] and sha(archive) == BASE
    arm["isolated_same_path_write_persisted_after_reopen"] = True
    arm["unmounted_after_write_probe"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    names = ("inventory", "archive", "legacy-tool", "base-mount", "tool", "mount-binary", "scratch", "output")
    for name in names:
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pack-command", choices=("pack", "pack-v2"), default="pack")
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    if args.output.exists() or any(ch in str(args.scratch) for ch in (",", ":", "\\")):
        parser.error("choose a new result file and scratch without OverlayFS option delimiters")
    namespace = os.readlink("/proc/self/ns/mnt")
    prior = os.environ.get("ANTON_RESIZE_PARENT_NS")
    if prior is None:
        env = os.environ | {"ANTON_RESIZE_PARENT_NS": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    assert prior != namespace
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_COUNT="0",
                      GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    assert sha(args.inventory) == INVENTORY and sha(args.archive) == BASE
    groups = json.loads(args.inventory.read_bytes())["groups"]
    rows, changes, donors, counts, directions = selection(groups)
    assert (len(groups), len(rows), len(changes)) == (12, 1480, 155)
    assert (directions["growth"], directions["shrink"]) == (21, 134)
    report = dict(state="running", trees=len(groups), files=len(rows), tree_pairs=66, counts=counts,
                  resized_destinations=len(changes), directions=directions,
                  original_resize_logical_bytes=sum(row["bytes"] for row in changes),
                  final_resize_logical_bytes=sum(row["after_bytes"] for row in changes),
                  final_workload_logical_bytes=sum(record["bytes"] for _, _, record, _ in rows),
                  resize_manifest_sha256=hashlib.sha256(json.dumps(changes).encode()).hexdigest(),
                  inventory_sha256=INVENTORY, archive_sha256=BASE, runner_sha256=sha(Path(__file__)),
                  pack_command=args.pack_command,
                  binary_sha256={name: sha(getattr(args, name))
                                 for name in ("legacy_tool", "base_mount", "tool", "mount_binary")},
                  kernel=os.uname().release, git=capacity.command("git", "--version"),
                  mkfs=capacity.command("mkfs.btrfs", "--version"), arms={})

    def save():
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(report, indent=2) + "\n")
        tmp.replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="recorded-resizes-", dir=args.scratch) as temp:
            run(args, Path(temp), groups, rows, changes, donors, report, save)
        assert sha(args.archive) == BASE and sha(args.inventory) == INVENTORY
        report["pinned_inputs_unchanged"] = True
        report["scratch_removed"] = not Path(temp).exists()
        report["state"] = "complete"
    except BaseException as exc:
        report["state"] = "failed"
        report["error_type"] = type(exc).__name__
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
