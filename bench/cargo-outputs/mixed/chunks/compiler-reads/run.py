"""Compare real rustc compile/link on matched native and mounted Cargo targets."""
import argparse
from contextlib import ExitStack
import importlib.util
from itertools import permutations
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("t3_mount_fixture", HERE.parent / "t3-open" / "run.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
capacity = fixture.capacity
replacement = fixture.replacement

ORDERS = tuple(permutations(("native", "mounted", "native-hot")))
SOURCE = 'use zerocopy::IntoBytes; fn main(){println!("{}",[98u8,99].as_bytes()[0]);}\n'


def filesystem(path):
    return capacity.command("findmnt", "-T", path, "-n", "-o", "FSTYPE")


def elapsed(start):
    return (time.monotonic_ns() - start) / 1e6


def inventory_rows(inventory):
    groups = json.loads(inventory.read_text())["groups"]
    changes, _ = replacement.derive(groups)
    rows, expected = [], []
    for i, group in enumerate(groups):
        for relative, original in sorted(group["files"].items()):
            parts = Path(relative).parts
            assert parts[0] == "target" and ".." not in parts
            donor = changes.get((i, relative), i)
            current = groups[donor]["files"][relative]
            source = Path(groups[donor]["root"]) / relative
            rows.append((i, relative, current, source))
            if donor != i:
                expected.append(dict(path=f"tree-{i:02}/{relative}", before=original["sha256"],
                                     after=current["sha256"], bytes=current["bytes"]))
    candidates = [row for row in rows if Path(row[1]).name.startswith("libzerocopy-")
                  and row[1].endswith(".rlib") and (row[0], row[1]) not in changes]
    selected = min(candidates, key=lambda row: ("release" not in row[1], row[1], row[0]))
    return rows, expected, selected, len(groups)


def native_cold_hint(directory):
    count = 0
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        with path.open("r+b") as artifact:
            os.fsync(artifact.fileno())
            os.posix_fadvise(artifact.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        count += 1
    return count


def timed_command(args, cwd):
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic_ns()
    result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=30)
    wall_ms = elapsed(started)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    usage = {key.removeprefix("ru_"): getattr(after, key) - getattr(before, key)
             for key in ("ru_utime", "ru_stime", "ru_minflt", "ru_majflt", "ru_inblock", "ru_oublock")}
    result.check_returncode()
    return result, dict(wall_ms=wall_ms, child_rusage=usage)


def counters_delta(sock, before):
    after = fixture.mount_replay.telemetry(sock)
    assert before.keys() == after.keys()
    deltas = {key: value - before[key] for key, value in after.items()}
    assert all(value >= 0 for value in deltas.values()) and deltas["decode_errors"] == 0
    return deltas, after


def builds(args, tree, relative, root, sock):
    source = root / "consumer.rs"
    source.write_text(SOURCE)
    exe = root / "consumer"
    compile_args = [args.rustc, os.path.relpath(source, tree), "--edition=2021",
                    "--extern", f"zerocopy={relative}", "-L", f"dependency={Path(relative).parent}",
                    "-o", os.path.relpath(exe, tree)]
    baseline = fixture.mount_replay.telemetry(sock) if sock else None
    assert baseline is None or not any(baseline.values())
    samples = []
    for index in range(1 + args.warm_builds):
        # Force a new executable and link every time. Dependency paths and pages stay warm.
        assert not exe.exists()
        compiler, sample = timed_command(compile_args, tree)
        assert compiler.stdout == b"" and compiler.stderr == b""
        if sock:
            sample["compiler_fuse_delta"], baseline = counters_delta(sock, baseline)
        binary, sample["execute"] = timed_command([exe], tree)
        assert binary.stdout == b"98\n" and binary.stderr == b""
        if sock:
            sample["execute_fuse_delta"], baseline = counters_delta(sock, baseline)
        sample.update(phase="cold" if index == 0 else "warm", stdout=binary.stdout.decode(),
                      compiler_exit_code=compiler.returncode, execute_exit_code=binary.returncode,
                      executable_sha256=capacity.digest(exe))
        exe.unlink()
        samples.append(sample)
    return samples


def stage_native_hot(lower, layers, selected):
    tree, relative, artifact, donor = selected
    started = time.monotonic_ns()
    metadata = (lower / f"tree-{tree:02}" / relative).stat()
    target = layers / f"upper-{tree:02}" / Path(relative).relative_to("target")
    target.parent.mkdir(parents=True)
    with replacement.read_input(donor) as source, target.open("xb") as output:
        shutil.copyfileobj(source, output, 1 << 20)
    target.chmod(stat.S_IMODE(metadata.st_mode))
    os.utime(target, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    materialized_ms = elapsed(started)
    staged = target.stat()
    assert metadata.st_size == staged.st_size == artifact["bytes"]
    assert stat.S_IMODE(metadata.st_mode) == stat.S_IMODE(staged.st_mode)
    assert metadata.st_mtime_ns == staged.st_mtime_ns
    return dict(copy_and_metadata_ms=materialized_ms, bytes=staged.st_size,
                mode=oct(stat.S_IMODE(staged.st_mode)), mtime_ns=staged.st_mtime_ns)


def trial(args, root, arm, rows, selected, groups, sidecar):
    (root / "trees").mkdir()
    trees = capacity.make_trees(root / "trees", range(groups))
    i, relative, artifact, _ = selected
    selected_tree = trees[i]
    sock = None
    record = dict(arm=arm)
    started = time.monotonic_ns()
    with ExitStack() as mounts:
        if arm != "native":
            lower, layers, sock = (root / name for name in ("lower", "layers", "stats"))
            lower.mkdir()
            layers.mkdir()
            mounts.enter_context(replacement.lower_mount(
                capacity, args.mount_binary, args.archive, sidecar, lower, sock))
            record["fuse_start_ms"] = elapsed(started)
            if arm == "native-hot":
                record["native_hot_materialization"] = stage_native_hot(lower, layers, selected)
            overlay_started = time.monotonic_ns()
            mounts.enter_context(capacity.connect(layers, trees, lower))
            record["overlay_attach_ms"] = elapsed(overlay_started)
            record["lower_filesystem"] = filesystem(lower)
            assert record["lower_filesystem"].startswith("fuse")
        else:
            capacity.copy_inputs(rows, trees)
            record["native_copy_ms"] = elapsed(started)
            hint_started = time.monotonic_ns()
            record["native_fadvise_files"] = native_cold_hint((selected_tree / relative).parent)
            record["native_fadvise_ms"] = elapsed(hint_started)
        record["target_filesystem"] = filesystem(selected_tree / "target")
        assert record["target_filesystem"] == ("overlay" if sock else filesystem(root))
        record["builds"] = builds(args, selected_tree, relative, root, sock)
        if arm == "mounted":
            assert record["builds"][0]["compiler_fuse_delta"]["reads"] > 0
        if arm == "native-hot":
            merged = (selected_tree / relative).stat()
            assert oct(stat.S_IMODE(merged.st_mode)) == record["native_hot_materialization"]["mode"]
            assert merged.st_mtime_ns == record["native_hot_materialization"]["mtime_ns"]
        record["payload_hashes_checked"] = capacity.verify(rows, trees, {})
        assert record["payload_hashes_checked"] == len(rows)
        assert (selected_tree / relative).stat().st_size == artifact["bytes"]
        record["git_worktrees_clean"] = len(trees)
        if sock:
            record["upper_regular_files"] = sum(path.is_file() for path in layers.glob("upper-*/**/*"))
            assert record["upper_regular_files"] == int(arm == "native-hot")
            record["fuse_counters_after_verification"] = fixture.mount_replay.telemetry(sock)
            assert record["fuse_counters_after_verification"]["decode_errors"] == 0
    if sock:
        assert not os.path.ismount(lower)
        assert not any(os.path.ismount(tree / "target") for tree in trees)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("inventory", "archive", "tool", "mount-binary", "scratch", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--rustc", type=Path, required=True, help="actual rustc binary from rustup which rustc")
    parser.add_argument("--warm-builds", type=int, default=5)
    args = parser.parse_args()
    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, value.resolve(strict=key != "output"))
    if args.output.exists() or not args.output.parent.is_dir() or args.warm_builds < 2:
        parser.error("a new output path and at least two warm builds are required")
    if any(delimiter in str(args.scratch) for delimiter in ",:\\"):
        parser.error("choose a scratch path without OverlayFS option delimiters")

    namespaces = tuple(os.readlink(f"/proc/self/ns/{key}") for key in ("user", "mnt", "net"))
    parent = os.environ.get("ANTON_COMPILER_PARENT_NS")
    if parent is None:
        env = os.environ | {"ANTON_COMPILER_PARENT_NS": ",".join(namespaces)}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private",
                              "--", sys.executable, "-B", *sys.argv], env)
    assert all(old != new for old, new in zip(parent.split(","), namespaces, strict=True))
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    assert replacement.sha(args.archive) == replacement.BASE
    assert replacement.sha(args.inventory) == replacement.INVENTORY
    rows, expected, selected, groups = inventory_rows(args.inventory)
    i, relative, artifact, donor = selected
    assert (len(rows), len(expected), groups) == (1480, 101, 12)
    assert replacement.sha(donor) == artifact["sha256"]
    record = dict(state="running", order=ORDERS, kernel=platform.release(),
                  host_filesystem=filesystem(args.scratch), namespaces=["user", "mount", "network"],
                  git=capacity.command("git", "--version"),
                  rustc=capacity.command(args.rustc, "-vV").splitlines(),
                  archive_sha256=replacement.BASE, inventory_sha256=replacement.INVENTORY,
                  mount_sha256=replacement.sha(args.mount_binary), tool_sha256=replacement.sha(args.tool),
                  runner_sha256=capacity.digest(Path(__file__)), payload_files=len(rows),
                  payload_logical_bytes=sum(row[2]["bytes"] for row in rows),
                  checkpoint_replacements=len(expected), warm_builds_per_arm=args.warm_builds,
                  selected_artifact=dict(tree=i, path=relative, **artifact), triplets=[])

    def save():
        with tempfile.NamedTemporaryFile(dir=args.output.parent, mode="w", delete=False) as output:
            json.dump(record, output, indent=2)
            output.write("\n")
        Path(output.name).replace(args.output)

    save()
    try:
        with tempfile.TemporaryDirectory(prefix="ac-", dir=args.scratch) as directory:
            lab = Path(directory)
            sidecar, preparation = fixture.stage_checkpoint(args, lab, rows, expected)
            record["checkpoint_preparation"] = {
                key: preparation[key] for key in ("files", "setup_wall_ms", "sha256")
            } | {"bytes": sidecar.stat().st_size}
            for number, order in enumerate(ORDERS, 1):
                triplet = dict(number=number, arms=[])
                record["triplets"].append(triplet)
                trial_root = lab / f"p-{number}"
                for arm in order:
                    # Match absolute path strings within the triplet with fresh files and mounts.
                    trial_root.mkdir()
                    result = trial(args, trial_root, arm, rows, selected, groups, sidecar)
                    shutil.rmtree(trial_root)
                    triplet["arms"].append(result)
                    save()
                    print(number, arm, [round(item["wall_ms"], 2) for item in result["builds"]], flush=True)
                hashes = {sample["executable_sha256"] for result in triplet["arms"]
                          for sample in result["builds"]}
                assert len(hashes) == 1
        record.update(state="complete", scratch_removed=not lab.exists())
        save()
    except BaseException as error:
        record.update(state="failed", error_type=type(error).__name__)
        save()
        raise


if __name__ == "__main__":
    main()
