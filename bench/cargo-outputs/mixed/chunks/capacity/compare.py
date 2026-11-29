"""Measure a compressed archive and private writable target mounts on matched Btrfs images."""
import argparse
from collections import Counter, defaultdict
import platform
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


def command(*args, **kwargs):
    return subprocess.check_output(args, text=True, timeout=300, **kwargs).strip()


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def capacity(root, scratch):
    with tempfile.NamedTemporaryFile(dir=scratch, suffix=".btrfs") as image:
        image.truncate(5 << 30)
        command("mkfs.btrfs", "-q", "-f", "-d", "single", "-m", "dup", "--compress",
                "zstd:3", "-r", root, image.name)
        tree = command("btrfs", "inspect-internal", "dump-tree", "--noscan", "-t", "block-group", image.name)
        groups = Counter()
        for used, kind, profile in re.findall(r"block group used (\d+) chunk_objectid \d+ flags (DATA|SYSTEM|METADATA)\|(\w+)", tree):
            assert (kind == "DATA" and profile == "single") or (kind != "DATA" and profile == "DUP")
            groups[kind] += int(used) * (1 if profile == "single" else 2)
        assert set(groups) == {"DATA", "METADATA", "SYSTEM"}
        return dict(physical_used_bytes=sum(groups.values()), **groups)


def make_trees(store, groups):
    master = store / "repository"
    command("git", "init", "--quiet", "--initial-branch=main", master)
    (master / ".gitignore").write_text("/target/\n")
    (master / "tracked.txt").write_text("tracked\n")
    command("git", "-C", master, "add", ".")
    command("git", "-C", master, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "--quiet", "-m", "fixture")
    trees = [store / f"tree-{i:02}" for i in range(len(groups))]
    for tree in trees:
        command("git", "-C", master, "worktree", "add", "--quiet", "--detach", tree, "HEAD")
        (tree / "target").mkdir()
    return trees


def copy_inputs(rows, trees):
    for i, relative, row, source in rows:
        dest = trees[i] / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME), "rb") as src, dest.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)


def connect(layers, trees, lower):
    connected = ExitStack()
    try:
        for i, tree in enumerate(trees):
            upper, work = (layers / f"{name}-{i:02}" for name in ("upper", "work"))
            upper.mkdir(exist_ok=True)
            work.mkdir(exist_ok=True)
            member = f"tree-{i:02}/target"
            options = f"lowerdir={lower/member},upperdir={upper},workdir={work},userxattr,index=off"
            command("mount", "-t", "overlay", "overlay", "-o", options, tree / "target")
            connected.callback(command, "umount", tree / "target")
    except BaseException:
        connected.close()
        raise
    return connected


def verify(rows, trees, edits):
    checked = 0
    for i, rel, row, _ in rows:
        expect = edits.get((i, rel), row["sha256"])
        if digest(trees[i] / rel) != expect:
            raise ValueError(f"content mismatch in tree {i}, {rel}")
        checked += 1
    for tree in trees:
        assert command("git", "-C", tree, "status", "--porcelain=v1") == ""
    return checked


def mutate(selection, trees, edits):
    for i, rel, _, _ in selection:
        if (i, rel) in edits:
            continue
        path = trees[i] / rel
        with path.open("r+b") as f:
            original = f.read(1)
            f.seek(0)
            f.write(bytes([original[0] ^ 1]))
        edits[i, rel] = digest(path)


def trial(arm, args, scratch, inventory, rows, comparison):
    store = scratch / arm
    store.mkdir()
    trees = make_trees(store, inventory["groups"])
    is_mount = arm == "mount"
    updates = {}
    phases = []
    counts = {}
    lower = scratch / "lower"
    layers = store / "layers"
    with ExitStack() as service:
        if is_mount:
            archive = store / "artifacts.pack"
            shutil.copyfile(args.archive, archive)
            assert digest(archive) == digest(args.archive)
            lower.mkdir()
            layers.mkdir()
            child = subprocess.Popen([args.mount_binary, archive, lower, scratch / "stats.sock", "--no-open"])
            def stop():
                try:
                    if os.path.ismount(lower):
                        command("umount", lower)
                    elif child.poll() is None:
                        child.terminate()
                finally:
                    try:
                        child.wait(10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(5)
            service.callback(stop)
            until = time.monotonic() + 15
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() > until:
                    raise RuntimeError("archive mount did not start")
                time.sleep(0.02)
        else:
            copy_inputs(rows, trees)
        for name, selected in comparison:
            with (connect(layers, trees, lower) if is_mount else ExitStack()):
                start = time.monotonic()
                mutate(selected, trees, updates)
                edit_time = time.monotonic() - start
                if name == "pristine":
                    for tree in trees:
                        (tree / "tracked.txt").write_text("changed\n")
                        assert command("git", "-C", tree, "status", "--porcelain") == "M tracked.txt"
                        command("git", "-C", tree, "restore", "tracked.txt")
                start = time.monotonic()
                counts[name] = verify(rows, trees, updates)
                verification_time = time.monotonic() - start
            allocation = capacity(store, scratch)
            copied_bytes = sum(p.stat().st_size for p in layers.glob("upper-*/**/*") if p.is_file()) if is_mount else None
            phases.append(dict(phase=name, edited_files=len(updates), upper_logical_bytes=copied_bytes,
                               edit_and_digest_s=edit_time, verify_s=verification_time, capacity=allocation))
            print(arm, name, allocation, flush=True)
        if is_mount:
            with connect(layers, trees, lower):
                counts["reattach"] = verify(rows, trees, updates)
    return dict(phases=phases, checksum_verifications=counts,
                verified_registered_worktrees=len(trees),
                edited_path_manifest_sha256=hashlib.sha256(json.dumps(sorted(
                    (i, rel, digest) for (i, rel), digest in updates.items())).encode()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("inventory", "archive", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--first", choices=("stock", "mount"), default="stock")
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    if any(ch in str(args.scratch) for ch in (",", ":", "\\")):
        parser.error("choose a scratch path without OverlayFS option delimiters")
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    namespace = os.readlink("/proc/self/ns/mnt")
    parent = os.environ.get("ANTON_CAPACITY_PARENT_MNT")
    if parent is None:
        env = os.environ | {"ANTON_CAPACITY_PARENT_MNT": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--", sys.executable, "-B", *sys.argv], env)
    if parent == namespace:
        parser.error("a new private mount namespace is required")
    if not args.output.parent.is_dir() or args.output.exists():
        parser.error("a new result path is required")
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_COUNT="0",
                      GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    inventory = json.loads(args.inventory.read_text())
    rows = []
    by_content = defaultdict(list)
    for i, group in enumerate(inventory["groups"]):
        for rel, row in sorted(group["files"].items()):
            path = Path(rel)
            if not path.parts or path.parts[0] != "target" or ".." in path.parts:
                raise ValueError("expected relative Cargo target paths")
            entry = (i, rel, row, Path(group["root"]) / path)
            rows.append(entry)
            by_content[rel, row["sha256"]].append(entry)
    repeated = [v[0] for v in by_content.values() if len(v) > 1]
    one_per_tree = []
    for i in range(len(inventory["groups"])):
        selection = next((r for r in rows if r[0] == i and len(by_content[r[1], r[2]["sha256"]]) > 1), None)
        if selection is None:
            parser.error(f"tree {i} has no eligible repeated file for the edit comparison")
        one_per_tree.append(selection)
    phases = [("pristine", []), ("one_edit_per_worktree", one_per_tree), ("cumulative_one_per_tree_plus_duplicate_groups", repeated)]
    report = dict(state="RUNNING", first=args.first, inputs=len(rows), groups=len(inventory["groups"]),
                  logical_bytes=sum(x[2]["bytes"] for x in rows), duplicate_groups=len(repeated),
                  archive_bytes=args.archive.stat().st_size, archive_sha256=digest(args.archive),
                  inventory_sha256=digest(args.inventory), kernel=platform.release(),
                  overlay_options=["userxattr", "index=off"], git=command("git", "--version"),
                  mount_sha256=digest(args.mount_binary), mkfs=command("mkfs.btrfs", "--version"),
                  source_sha256=digest(Path(__file__)), runs={})
    with tempfile.TemporaryDirectory(prefix="overlay-capacity-", dir=args.scratch) as temp:
        scratch = Path(temp)
        empty = scratch / "empty"
        empty.mkdir()
        report["empty"] = capacity(empty, scratch)
        for arm in (args.first, "mount" if args.first == "stock" else "stock"):
            report["runs"][arm] = trial(arm, args, scratch, inventory, rows, phases)
            args.output.write_text(json.dumps(report, indent=2) + "\n")
        assert report["runs"]["stock"]["edited_path_manifest_sha256"] == report["runs"]["mount"]["edited_path_manifest_sha256"]
        report["state"] = "COMPLETE"
        args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
