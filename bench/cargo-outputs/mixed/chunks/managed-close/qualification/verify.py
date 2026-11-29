"""Compare manifest-based and automatic capture of real detached Cargo copy-ups."""
import argparse
from contextlib import contextmanager, ExitStack
from itertools import permutations
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
SHAPES = ("same", "shrink", "grow")
EDIT_COUNT = 4
TREE_COUNT = 3
ORDER = (("manual", "auto"), ("auto", "manual")) * 2
STAMP = 1_730_000_000_001_234_567
MAX_SELECTED = 4 << 20


def run(*argv):
    return subprocess.check_output(argv, timeout=90, text=True).strip()


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def json_write(path, data):
    path.write_text(json.dumps(data) + "\n")


def attrs(path):
    info = path.stat()
    return dict(mode=stat.S_IMODE(info.st_mode), mtime_ns=info.st_mtime_ns,
                uid=info.st_uid, gid=info.st_gid)


def record(path):
    return dict(bytes=path.stat().st_size, sha256=digest(path), **attrs(path))


def choose(inventory):
    groups = json.loads(inventory.read_text())["groups"]
    common = {}
    for index, group in enumerate(groups):
        for rel, data in group["files"].items():
            if Path(rel).suffix in (".rlib", ".rmeta") and 65536 <= data["bytes"] <= MAX_SELECTED:
                common.setdefault(rel, []).append((index, data))
    choices = {shape: [] for shape in SHAPES}
    for rel, rows in common.items():
        for (index, left), (other, right) in permutations(rows, 2):
            change = right["bytes"] - left["bytes"]
            if left["sha256"] == right["sha256"] or abs(change) > 1 << 20:
                continue
            shape = "grow" if change > 0 else "shrink" if change < 0 else "same"
            choices[shape].append((abs(left["bytes"] - (2 << 20)), abs(change), rel, index, other))
    selected = []
    used = set()
    for shape in SHAPES:
        count = 0
        for _, _, rel, index, other in sorted(choices[shape]):
            if rel in used:
                continue
            used.add(rel)
            left, right = groups[index], groups[other]
            selected.append((shape, Path(rel).suffix, Path(left["root"]) / rel, left["files"][rel],
                             Path(right["root"]) / rel, right["files"][rel]))
            count += 1
            if count == EDIT_COUNT:
                break
        assert count == EDIT_COUNT
    for side, (_, suffix, src, contract, _, _) in zip(("mode", "mtime"), selected):
        selected.append((side, suffix, src, contract, src, contract))
    return selected


def fixture(root, selected):
    repo = root / "repo"
    run("git", "init", "-q", "--initial-branch=main", repo)
    (repo / ".gitignore").write_text("/target/\n")
    (repo / "tracked.txt").write_text("Base fixture\n")
    run("git", "-C", repo, "add", ".")
    run("git", "-C", repo, "-c", "user.name=Local fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "Base fixture")
    head = run("git", "-C", repo, "rev-parse", "HEAD")
    trees = []
    for i in range(TREE_COUNT):
        target = root / f"tree-{i:02}"
        run("git", "-C", repo, "worktree", "add", "-qb", f"close-{i}", target, "main")
        (target / "target/debug/deps").mkdir(parents=True)
        trees.append(target)
    oracle, edits, groups = {}, {}, [dict(root=str(path), files={}) for path in trees]
    for n, (shape, suffix, src, before, donor, after) in enumerate(selected):
        i = n % TREE_COUNT
        peer = (i + 1) % TREE_COUNT
        relative = f"target/debug/deps/artifact-{n:02}{suffix}"
        for index in (i, peer):
            path = trees[index] / relative
            shutil.copyfile(src, path)
            path.chmod(0o640 if n % 2 else 0o644)
            stamp = STAMP + n * 103 + index
            os.utime(path, ns=(stamp, stamp))
            details = record(path)
            assert details["sha256"] == before["sha256"] and details["bytes"] == before["bytes"]
            oracle[f"tree-{index:02}/{relative}"] = details
            groups[index]["files"][relative] = before
        name = f"tree-{i:02}/{relative}"
        edits[name] = dict(shape=shape, donor=donor, contract=after,
                           old=oracle[name], peer=f"tree-{peer:02}/{relative}")
    (trees[-1] / "tracked.txt").write_text("Separate uncommitted Git edit\n")
    dirs = {}
    for index, tree in enumerate(trees):
        dirs[f"tree-{index:02}"] = attrs(tree)
        for level, relative in enumerate(("target", "target/debug", "target/debug/deps")):
            path = tree / relative
            path.chmod(0o750 if level % 2 else 0o755)
            stamp = STAMP + (index+1) * 1041 + level
            os.utime(path, ns=(stamp, stamp))
            dirs[f"tree-{index:02}/{relative}"] = attrs(path)
    inventory = root / "inventory.json"
    json_write(inventory, dict(groups=groups))
    return trees, head, oracle, edits, dirs, inventory


def git_checks(trees, head):
    for i, tree in enumerate(trees):
        assert run("git", "-C", tree, "branch", "--show-current") == f"close-{i}"
        assert run("git", "-C", tree, "rev-parse", "HEAD") == head
        expected = b" M tracked.txt\n" if i == len(trees)-1 else b""
        assert subprocess.check_output(
            ["git", "-C", tree, "status", "--porcelain=v1", "-uall"], timeout=10) == expected
    assert (trees[-1] / "tracked.txt").read_text() == "Separate uncommitted Git edit\n"


@contextmanager
def lower_mount(binary, archive, sidecar, metadata, root, label):
    lower = root / "lower"
    lower.mkdir(exist_ok=True)
    endpoint = root / f"{label}.sock"
    with (root / f"{label}.log").open("wb") as log:
        command = [binary, archive, sidecar, lower, endpoint, "--base-metadata", metadata, "--no-open"]
        child = subprocess.Popen(command, stdout=log, stderr=log)
        try:
            timeout = time.monotonic() + 15
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() > timeout:
                    diagnostic = (root / f"{label}.log").read_text().replace(str(root), "<fixture>")
                    raise RuntimeError("FUSE mount failed " + diagnostic.strip())
                time.sleep(.005)
            yield lower
        finally:
            if os.path.ismount(lower):
                run("umount", lower)
            if child.poll() is None:
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=5)
    assert not os.path.ismount(lower)


def overlays(trees, lower, layers):
    layers.mkdir(exist_ok=True)
    group = ExitStack()
    try:
        for i, tree in enumerate(trees):
            upper, work = (layers / f"{name}-{i:02}" for name in ("upper", "work"))
            reference = lower / f"tree-{i:02}/target"
            if not upper.exists():
                upper.mkdir()
                origin = reference.stat()
                upper.chmod(stat.S_IMODE(origin.st_mode))
                os.utime(upper, ns=(origin.st_atime_ns, origin.st_mtime_ns))
            work.mkdir(exist_ok=True)
            options = f"lowerdir={reference},upperdir={upper},workdir={work},userxattr,index=off"
            run("mount", "-t", "overlay", "overlay", "-o", options, tree / "target")
            group.callback(run, "umount", tree / "target")
    except BaseException:
        group.close()
        raise
    return group


def upper_path(layers, scoped):
    tree, rel = scoped.split("/", 1)
    return layers / tree.replace("tree-", "upper-", 1) / Path(rel).relative_to("target")


def edit(root, lower, edits, oracle):
    final = oracle.copy()
    for n, (name, case) in enumerate(edits.items()):
        path = root / name
        old = case["old"]
        shape = case["shape"]
        if shape in SHAPES:
            with case["donor"].open("rb") as source, path.open("r+b") as output:
                shutil.copyfileobj(source, output)
                output.truncate()
                os.fsync(output.fileno())
        mode = 0o600 if shape != "mtime" else old["mode"]
        mtime = STAMP + 4_027_000 + n if shape != "mode" else old["mtime_ns"]
        path.chmod(mode)
        os.utime(path, ns=(mtime, mtime))
        obtained = record(path)
        assert obtained == case["contract"] | dict(mode=mode, mtime_ns=mtime,
                                                   uid=os.getuid(), gid=os.getgid())
        final[name] = obtained
        assert record(lower / name) == old
        peer = case["peer"]
        assert record(root / peer) == oracle[peer]
    return final


def directory_diff(layers, originals):
    differences = []
    for name, info in originals.items():
        if "/" not in name:
            continue
        candidate = upper_path(layers, name)
        if candidate.exists():
            observed = attrs(candidate)
            if observed != info:
                differences.append(dict(depth=len(Path(name).parts), differences=sorted(
                    key for key in info if info[key] != observed[key])))
    return differences


def manifest(layers, edits, final, output):
    rows = []
    for name, edit in edits.items():
        info = record(upper_path(layers, name))
        assert info == final[name]
        original = edit["old"]
        rows.append(dict(path=name, before=original["sha256"], after=info["sha256"],
                         bytes=original["bytes"], after_bytes=info["bytes"]))
    json_write(output, rows)


def timed_pack(command, root):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic_ns()
    result = subprocess.run(command, capture_output=True, text=True, timeout=90)
    wall = (time.monotonic_ns() - started) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if result.returncode:
        print(result.stderr.replace(str(root), "<fixture>"), file=sys.stderr)
        raise RuntimeError("capture command failed")
    counters = json.loads(result.stdout)
    counters.update(wall_ms=wall, cpu_ms=1000*((after.ru_utime-before.ru_utime)+(after.ru_stime-before.ru_stime)),
                    filesystem_input_ops=after.ru_inblock-before.ru_inblock)
    return counters


def reopen(args, root, trees, head, archive, sidecar, metadata, oracle, dirs, label):
    layers = root / f"layers-{label}"
    with lower_mount(args.mount, archive, sidecar, metadata, root, label) as lower:
        with overlays(trees, lower, layers):
            for base in (lower, root):
                paths = (file.relative_to(base).as_posix() for file in base.glob("tree-*/target/**/*")
                         if file.is_file())
                assert set(paths) == oracle.keys()
            for name, expected in oracle.items():
                assert record(lower / name) == expected
                assert record(root / name) == expected
                assert os.listxattr(lower / name) == []
            for name, info in dirs.items():
                assert attrs(lower / name) == info
                if "/" in name:
                    assert attrs(root / name) == info
            assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
            git_checks(trees, head)
    assert all(not os.path.ismount(t / "target") for t in trees)
    return dict(verified_files_per_view=len(oracle), verified_lower_directories=len(dirs),
                verified_merged_target_directories=sum("/" in name for name in dirs),
                clean_git_worktrees=2, tracked_edit_worktrees=1, named_branches_verified=3)


def snapshot(layers):
    state = {}
    for path in [*layers.glob("upper-*"), *layers.glob("upper-*/**/*")]:
        details = record(path) if path.is_file() else attrs(path)
        names = sorted(os.listxattr(path))
        details["xattrs"] = [(name, os.getxattr(path, name)) for name in names]
        inode = path.stat()
        details.update(device=inode.st_dev, inode=inode.st_ino)
        state[path.relative_to(layers)] = details
    return state


def unsupported(args, root, trees, head, archive, seed, metadata, layers, final):
    name = "tree-02/target/debug/deps/unsupported.rmeta"
    out = root / "rejected.side"
    seed_sha = digest(seed)
    with lower_mount(args.mount, archive, seed, metadata, root, "unsupported-write") as lower:
        with overlays(trees, lower, layers):
            (root / name).write_bytes(b"Unexpected namespace addition.\n")
            creation = record(root / name)
    prior = snapshot(layers)
    observed = subprocess.run(
        [args.candidate, "pack-auto", archive, layers, out, "--base-metadata", metadata],
        capture_output=True, text=True, timeout=90)
    assert observed.returncode == 3 and not out.exists()
    assert digest(seed) == seed_sha
    assert snapshot(layers) == prior
    with lower_mount(args.mount, archive, seed, metadata, root, "unsupported-reopen") as lower:
        with overlays(trees, lower, layers):
            assert record(root / name) == creation and not (lower / name).exists()
            for scoped, expected in final.items():
                assert record(root / scoped) == expected
            git_checks(trees, head)
    diagnostic = observed.stderr.replace(str(root), "<fixture>").strip().splitlines()[0]
    return dict(exit_code=observed.returncode, diagnostic=diagnostic,
                unsupported_namespace_additions=1, output_absent=True,
                original_checkpoint_unchanged=True,
                detached_upper_files_retained=sum("sha256" in value for value in prior.values()),
                detached_upper_modes_times_xattrs_and_inodes_unchanged=True,
                original_merged_contents_and_git_verified=True)


def independent_write(args, root, trees, head, archive, sidecar, metadata, edits, final):
    name, case = next(iter(edits.items()))
    peer = case["peer"]
    path = root / name
    layers = root / "layers-auto"
    with lower_mount(args.mount, archive, sidecar, metadata, root, "auto-write") as lower:
        with overlays(trees, lower, layers):
            with path.open("r+b") as handle:
                first = handle.read(1)
                handle.seek(0)
                handle.write(bytes([first[0] ^ 1]))
                handle.flush()
                os.fsync(handle.fileno())
            after = record(path)
            assert after["sha256"] != final[name]["sha256"]
            assert record(root / peer) == final[peer]
            assert record(lower / name) == final[name]
    with lower_mount(args.mount, archive, sidecar, metadata, root, "auto-written-reopen") as lower:
        with overlays(trees, lower, layers):
            assert record(path) == after and record(root / peer) == final[peer]
            assert record(lower / name) == final[name]
            git_checks(trees, head)
    return dict(reopened_private_edit=True, lower_and_sibling_unchanged=True)


def prepare(args, root, report):
    selected = choose(args.inventory)
    trees, head, oracle, edits, dirs, iv = fixture(root, selected)
    archive, metadata, seed = (root / name for name in ("archive.anton", "base-metadata", "seed.side"))
    layers = root / "active-layers"
    layers.mkdir()
    expected = root / "empty.json"
    json_write(expected, [])
    run(args.writer, "create-indexed", iv, archive)
    captured = json.loads(run(args.baseline, "capture-base-metadata", archive, metadata, *trees))
    assert captured["files"] == len(oracle) and captured["directories"] == len(dirs)
    run(args.baseline, "pack-metadata", archive, layers, expected, seed)
    report.update(archive_bytes=archive.stat().st_size, archive_sha256=digest(archive),
                  base_metadata_sha256=digest(metadata), original_files=len(oracle),
                  edits=[dict(shape=case["shape"], before=case["old"]["bytes"],
                              after=case["contract"]["bytes"]) for case in edits.values()],
                  detached_directory_metadata_differences=None)
    plan = dict(trees=trees, head=head, oracle=oracle, edits=edits, dirs=dirs)
    (root / "private-fixture.json").write_text(json.dumps(plan, default=os.fspath))


def experiment(args, root, report, save):
    plan = json.loads((root / "private-fixture.json").read_text())
    trees = [Path(tree) for tree in plan["trees"]]
    head, oracle, edits, dirs = (plan[key] for key in ("head", "oracle", "edits", "dirs"))
    # ANTMETA1 was captured under the host owner. The private mount exposes its mapped IDs.
    for row in [*oracle.values(), *dirs.values(), *(edit["old"] for edit in edits.values())]:
        row.update(uid=os.geteuid(), gid=os.getegid())
    for item in edits.values():
        item["donor"] = Path(item["donor"])
    archive, metadata, seed, layers = (root / name for name in (
        "archive.anton", "base-metadata", "seed.side", "active-layers"))
    for tree in trees:
        shutil.rmtree(tree / "target")
        (tree / "target").mkdir()
    with lower_mount(args.mount, archive, seed, metadata, root, "edit") as lower:
        with overlays(trees, lower, layers):
            git_checks(trees, head)
            final = edit(root, lower, edits, oracle)
            git_checks(trees, head)
    assert not any(os.path.ismount(t / "target") for t in trees)
    report["detached_directory_metadata_differences"] = directory_diff(layers, dirs)
    report["native_detached_bytes"] = sum(upper_path(layers, key).stat().st_size for key in edits)
    save()
    known = root / "known.json"
    baseline_side = root / "baseline.side"
    manifest(layers, edits, final, known)
    report["frozen_baseline"] = timed_pack(
        [args.baseline, "pack-metadata", archive, layers, known, baseline_side], root)
    report["frozen_baseline"]["sha256"] = digest(baseline_side)
    report["frozen_baseline_reopen"] = reopen(
        args, root, trees, head, archive, baseline_side, metadata, final, dirs, "baseline")
    save()
    if args.candidate is None:
        return
    for n, order in enumerate(ORDER, 1):
        pair = dict(number=n, arms=[])
        for arm in order:
            side = root / f"{arm}-{n}.side"
            if arm == "manual":
                manifest_path = root / f"manual-{n}.json"
                started = time.monotonic_ns()
                manifest(layers, edits, final, manifest_path)
                prep_ms = (time.monotonic_ns()-started)/1e6
                command = [args.candidate, "pack-metadata", archive, layers, manifest_path, side]
            else:
                prep_ms = 0
                command = [args.candidate, "pack-auto", archive, layers, side, "--base-metadata", metadata]
            stats = timed_pack(command, root)
            assert stats["files"] == len(edits)
            stats.update(arm=arm, manual_manifest_ms=prep_ms, total_with_manifest_ms=prep_ms+stats["wall_ms"],
                         sha256=digest(side), actual_sidecar_bytes=side.stat().st_size)
            pair["arms"].append(stats)
            print(n, arm, round(stats["wall_ms"],2), round(prep_ms,2), flush=True)
        report["pairs"].append(pair)
        save()
    assert {arm["sha256"] for pair in report["pairs"] for arm in pair["arms"]} == {
        report["frozen_baseline"]["sha256"]
    }
    report["all_sidecars_byte_identical"] = True
    report["candidate_manual_reopen"] = reopen(
        args, root, trees, head, archive, root/"manual-1.side", metadata, final, dirs, "manual")
    report["candidate_auto_reopen"] = reopen(
        args, root, trees, head, archive, root/"auto-1.side", metadata, final, dirs, "auto")
    report["candidate_auto_private_write"] = independent_write(
        args, root, trees, head, archive, root/"auto-1.side", metadata, edits, final)
    report["negative"] = unsupported(
        args, root, trees, head, archive, seed, metadata, layers, final)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("writer", "baseline", "mount", "inventory", "scratch", "output"):
        parser.add_argument("--"+flag, type=Path, required=True)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--candidate-source", help="Git or immutable source export digest")
    parser.add_argument("--mounted-root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, value.resolve(strict=key != "output"))
    if args.output.exists() and args.mounted_root is None:
        parser.error("choose a new output")
    if args.candidate and not args.candidate_source:
        parser.error("provide the exact candidate source identity")
    current = tuple(os.readlink(f"/proc/self/ns/{k}") for k in ("user","mnt","net"))
    parent = os.environ.get("ANTON_MANAGED_CLOSE_NS")
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    report = (json.loads(args.output.read_text()) if args.mounted_root else dict(
                  state="running", kernel=os.uname().release, arch=os.uname().machine,
                  filesystem=run("findmnt","-T",args.scratch,"-n","-o","FSTYPE"),
                  baseline_source="f41e220", candidate_source=args.candidate_source, pairs=[],
                  sha256={key:digest(getattr(args,key)) for key in ("writer","baseline","candidate","mount","inventory")
                          if getattr(args,key) is not None}, runner_sha256=digest(Path(__file__))))
    def save():
        pending=args.output.with_suffix(args.output.suffix+".tmp")
        pending.write_text(json.dumps(report, indent=2) + "\n")
        pending.replace(args.output)
    if args.mounted_root:
        assert parent and all(a!=b for a,b in zip(current,parent.split(","),strict=True))
        experiment(args,args.mounted_root,report,save)
        save()
        return
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="mc-",dir=args.scratch) as temp:
            root=Path(temp)
            prepare(args,root,report)
            save()
            env = os.environ | {"ANTON_MANAGED_CLOSE_NS":",".join(current)}
            command = ["unshare","-Urnm","--propagation","private","--",sys.executable,"-B",
                       *sys.argv,"--mounted-root",str(root)]
            child = subprocess.run(command,env=env,timeout=300)
            report = json.loads(args.output.read_text())
            child.check_returncode()
        report.update(state="complete",scratch_removed=not root.exists())
        save()
    except BaseException as error:
        report.update(state="failed",error_type=type(error).__name__)
        save()
        raise


if __name__=="__main__":
    main()
