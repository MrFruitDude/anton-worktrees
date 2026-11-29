"""Measure a learned Linux FUSE page-cache profile with real rustc."""
import argparse
from contextlib import contextmanager
import hashlib
from itertools import permutations
import json
import os
from pathlib import Path
import runpy
import shutil
import statistics
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
COMPILER = runpy.run_path(str(HERE.parent / "compiler-reads" / "run.py"))
CAPACITY = COMPILER["capacity"]
REPLACEMENT = COMPILER["replacement"]
MOUNT = COMPILER["fixture"].mount_replay
ORDER = (("on-demand", "prewarm"), ("prewarm", "on-demand"),
         ("prewarm", "on-demand"), ("on-demand", "prewarm"))
TRIPLET_ORDER = tuple(permutations(("on-demand", "prewarm", "prewarm-exact")))
WARM_COMMANDS = {"prewarm": "warm", "prewarm-exact": "warm-exact"}
BUDGET = 32 << 20


def operation(command, cwd, socket):
    before = MOUNT.telemetry(socket)
    result, cost = COMPILER["timed_command"](command, cwd)
    cost["fuse_delta"], _ = COMPILER["counters_delta"](socket, before)
    return result, cost


def pages(profile):
    page = profile["page_size"]
    assert page > 0
    return {(row["path"], index)
            for row in profile["files"]
            for start, length in row["spans"]
            for index in range(start // page, (start + length + page - 1) // page)}


def profile_size(profile):
    return sum(length for row in profile["files"] for _, length in row["spans"])


def profile_summary(profile, selected):
    return dict(files_examined=profile["files_examined"], files_with_pages=len(profile["files"]),
                spans=sum(len(row["spans"]) for row in profile["files"]), pages=len(pages(profile)),
                bytes=profile_size(profile),
                selected_artifact_pages=sum(name == selected for name, _ in pages(profile)),
                limit_reached=profile_size(profile) + profile["page_size"] > BUDGET)


def scan(args, scratch, lower, sock, state):
    result, cost = operation([args.study, "scan", lower, state["generation"]], scratch, sock)
    assert result.stderr == b""
    profile = json.loads(result.stdout)
    assert profile["generation"] == state["generation"]
    return profile, profile_summary(profile, state["target_artifact"]) | {"cost": cost}


def build(args, scratch, tree, sock, relative):
    source = scratch / "consumer.rs"
    if not source.exists():
        source.write_text(COMPILER["SOURCE"])
    exe = scratch / "consumer"
    assert not exe.exists()
    command = [args.rustc, os.path.relpath(source, tree), "--edition=2021", "--extern",
               f"zerocopy={relative}", "-L", f"dependency={Path(relative).parent}",
               "-o", os.path.relpath(exe, tree)]
    compiler, compile_cost = operation(command, tree, sock)
    assert compiler.stdout == compiler.stderr == b""
    result, exec_cost = operation([exe], tree, sock)
    assert result.stdout == b"98\n" and result.stderr == b""
    key = CAPACITY.digest(exe)
    exe.unlink()
    return dict(compiler=compile_cost, execution=exec_cost, executable_sha256=key,
                output=result.stdout.decode(), executable_removed=True)


@contextmanager
def independent_mount(args, root, group_count, checkpoint, selected):
    lower, store, layers = (root / name for name in ("lower", "trees", "layers"))
    for folder in (lower, store, layers):
        folder.mkdir()
    sock = root / "metrics"
    trees = CAPACITY.make_trees(store, range(group_count))
    with MOUNT.mount_lower(CAPACITY, args.mount_binary, args.archive, checkpoint, lower, sock) as ms:
        with CAPACITY.connect(layers, trees, lower):
            tree = trees[selected]
            target = lower / f"tree-{selected:02}" / "target"
            assert COMPILER["filesystem"](lower).startswith("fuse")
            assert COMPILER["filesystem"](tree / "target") == "overlay"
            assert not any(MOUNT.telemetry(sock).values())
            yield target, sock, tree, ms
            assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))
            assert all(CAPACITY.command("git", "-C", t, "status", "--porcelain=v1") == "" for t in trees)
    assert not os.path.ismount(lower) and all(not os.path.ismount(t / "target") for t in trees)


def train(args, lab, state, checkpoint):
    root = lab / "learn"
    root.mkdir()
    with independent_mount(args, root, state["groups"], checkpoint, state["tree"]) as mounted:
        lower, sock, tree, ready = mounted
        fresh, initial = scan(args, root, lower, sock, state)
        assert fresh["files_examined"] == state["candidate_files"]
        compiler = build(args, root, tree, sock, state["relative"])
        learned, final = scan(args, root, lower, sock, state)
        matched = not initial["pages"] and final["selected_artifact_pages"] > 0
        scan_payload = sum(row["cost"]["fuse_delta"]["bytes"] for row in (initial, final))
        valid = matched and not scan_payload and compiler["compiler"]["fuse_delta"]["bytes"] > 0
        if not valid:
            # Independently demand a 4 KiB read and record the residency response.
            before = MOUNT.telemetry(sock)
            descriptor = os.open(lower / state["target_artifact"], os.O_RDONLY)
            try:
                assert len(os.pread(descriptor, 4096, 0)) == 4096
            finally:
                os.close(descriptor)
            demand, _ = COMPILER["counters_delta"](sock, before)
            _, after = scan(args, root, lower, sock, state)
            control = dict(explicit_pread_fuse_delta=demand, after=after)
        else:
            control = None
    destination = lab / "private-profile.json"
    destination.write_bytes(json.dumps(learned, separators=(",", ":")).encode())
    return learned, destination, dict(fuse_ready_ms=ready, fresh_scan=initial, compiler=compiler,
                                      learned_scan=final, profile_logical_bytes=destination.stat().st_size,
                                      scan_payload_bytes=scan_payload, valid=valid, failed_scan_control=control)


def guard(args, lower, sock, profile, state, mode):
    before = MOUNT.telemetry(sock)
    invalid = subprocess.run([args.study, mode, lower, state["generation"] + "-foreign", profile],
                             capture_output=True, text=True, timeout=20)
    delta, _ = COMPILER["counters_delta"](sock, before)
    assert invalid.returncode != 0 and "different generation or pages" in invalid.stderr
    assert not invalid.stdout and not any(delta.values())
    return dict(exit_code=invalid.returncode, fuse_delta=delta)


def sample(args, root, state, checkpoint, arm, saved, learned, check_generation=False):
    with independent_mount(args, root, state["groups"], checkpoint, state["tree"]) as mounted:
        lower, sock, tree, ready = mounted
        _, fresh = scan(args, root, lower, sock, state)
        assert fresh["pages"] == 0 and fresh["cost"]["fuse_delta"]["bytes"] == 0
        assert fresh["files_examined"] == state["candidate_files"]
        warm_command = WARM_COMMANDS.get(arm)
        mismatch = guard(args, lower, sock, saved, state, warm_command) if check_generation else None
        if warm_command:
            command = [args.study, warm_command, lower, state["generation"], saved]
            result, warm = operation(command, root, sock)
            assert result.stderr == b""
            assert int(result.stdout) == profile_size(learned)
            warm["requested_bytes"] = int(result.stdout)
        else:
            warm = None
        consumer = build(args, root, tree, sock, state["relative"])
        current, final = scan(args, root, lower, sock, state)
        assert final["cost"]["fuse_delta"]["bytes"] == 0
        learned_pages, current_pages = pages(learned), pages(current)
        compile_cost = consumer["compiler"]
        warm_ms = warm["wall_ms"] if warm else 0
        warm_fuse = warm["fuse_delta"] if warm else dict.fromkeys(compile_cost["fuse_delta"], 0)
        warm_cpu = sum(warm["child_rusage"][key] for key in ("utime", "stime")) if warm else 0
        result = dict(
            arm=arm, fuse_ready_ms=ready, initial_scan=fresh, warm=warm, consumer=consumer,
            final_scan=final, generation_guard=mismatch, upper_regular_files=0, git_worktrees_clean=state["groups"],
            learned_pages_missing_after_compile=len(learned_pages - current_pages),
            additional_pages_after_compile=len(current_pages - learned_pages),
            warm_plus_compile_ms=warm_ms + compile_cost["wall_ms"],
            warm_plus_compile_child_cpu_s=warm_cpu + sum(compile_cost["child_rusage"][key] for key in ("utime", "stime")),
            warm_plus_compile_fuse={key: value + warm_fuse[key] for key, value in compile_cost["fuse_delta"].items()},
        )
    return result | {"clean_unmount": True}


def summarise(pairs, before_arm, after_arm):
    def value(arm, key):
        if key == "warm_ms":
            return arm["warm"]["wall_ms"] if arm["warm"] else 0
        if key == "compile_ms":
            return arm["consumer"]["compiler"]["wall_ms"]
        if key == "compile_fuse_bytes":
            return arm["consumer"]["compiler"]["fuse_delta"]["bytes"]
        if key == "warm_plus_compile_fuse_bytes":
            return arm["warm_plus_compile_fuse"]["bytes"]
        return arm[key]

    output = {}
    for key in ("warm_ms", "compile_ms", "warm_plus_compile_ms", "warm_plus_compile_child_cpu_s",
                "compile_fuse_bytes", "warm_plus_compile_fuse_bytes"):
        baseline, warm = [], []
        for rows in pairs:
            ordered = {row["arm"]: row for row in rows}
            baseline.append(value(ordered[before_arm], key))
            warm.append(value(ordered[after_arm], key))
        differences = [b - a for a, b in zip(baseline, warm, strict=True)]
        output[key] = dict(before_arm=before_arm, before_median=statistics.median(baseline),
                           after_arm=after_arm, after_median=statistics.median(warm),
                           paired_after_minus_before=differences, paired_median_delta=statistics.median(differences))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "tool", "mount-binary", "study", "rustc", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--include-exact", action="store_true", help="run six counterbalanced triplets with warm-exact")
    args = parser.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve(strict=name != "output"))
    orders = TRIPLET_ORDER if args.include_exact else ORDER
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("choose a new output")
    if any(char in str(args.scratch) for char in ",:\\"):
        parser.error("scratch contains OverlayFS delimiters")
    parent = os.environ.get("ANTON_WORKINGSET_PARENT_NS")
    namespace = os.readlink("/proc/self/ns/mnt")
    if not parent:
        env = os.environ | {"ANTON_WORKINGSET_PARENT_NS": namespace}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private",
                              "--", sys.executable, "-B", *sys.argv], env)
    assert namespace != parent
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    archive_sha = REPLACEMENT.sha(args.archive)
    inventory_sha = REPLACEMENT.sha(args.inventory)
    assert archive_sha == REPLACEMENT.BASE and inventory_sha == REPLACEMENT.INVENTORY
    _, _, selected, group_count = COMPILER["inventory_rows"](args.inventory)
    index, relative, artifact, donor = selected
    assert REPLACEMENT.sha(donor) == artifact["sha256"]
    groups = json.loads(args.inventory.read_text())["groups"]
    state = dict(tree=index, relative=relative, target_artifact=Path(relative).relative_to("target").as_posix(),
                 groups=group_count, candidate_files=len(groups[index]["files"]))
    result = dict(kernel=os.uname().release, host_fs=COMPILER["filesystem"](args.scratch),
                  rustc=CAPACITY.command(args.rustc, "-vV").splitlines(),
                  archive_sha256=archive_sha, inventory_sha256=inventory_sha,
                  runner_sha256=CAPACITY.digest(Path(__file__)),
                  binary_sha256={name: REPLACEMENT.sha(getattr(args, name))
                                 for name in ("tool", "mount_binary", "study", "rustc")},
                  selected_artifact=dict(tree_index=index, extension=Path(relative).suffix,
                                         content_sha256=artifact["sha256"], bytes=artifact["bytes"]),
                  candidate_files=state["candidate_files"], mounts_per_arm=len(orders),
                  planned_order=orders, trials=[])
    with tempfile.TemporaryDirectory(prefix="anton-ws-", dir=args.scratch) as tmp:
        lab = Path(tmp)
        layers, manifest, checkpoint = (lab / name for name in ("seed-layers", "seed.json", "seed.side"))
        layers.mkdir()
        manifest.write_text("[]")
        seed = json.loads(CAPACITY.command(args.tool, "pack", args.archive, layers, manifest, checkpoint))
        assert seed["files"] == 0
        checkpoint_sha = CAPACITY.digest(checkpoint)
        state["generation"] = hashlib.sha256(
            f"{archive_sha}:{checkpoint_sha}:{state['tree']}:{artifact['sha256']}".encode()
        ).hexdigest()
        learned, saved, learned_result = train(args, lab, state, checkpoint)
        result.update(training=learned_result, checkpoint_sha256=checkpoint_sha, checkpoint_bytes=checkpoint.stat().st_size,
                      generation=state["generation"])
        print("learned", learned_result["valid"], learned_result["learned_scan"]["pages"], flush=True)
        if learned_result["valid"]:
            for pair, order in enumerate(orders, 1):
                records = []
                for arm in order:
                    root = lab / f"pair-{pair}"
                    root.mkdir()
                    row = sample(args, root, state, checkpoint, arm, saved, learned,
                                 check_generation=pair == 1 and arm in WARM_COMMANDS)
                    records.append(row)
                    shutil.rmtree(root)
                    print(f"trial {pair} {arm}: {row['warm_plus_compile_ms']:.1f} ms", flush=True)
                hashes = {row["consumer"]["executable_sha256"] for row in records}
                assert hashes == {learned_result["compiler"]["executable_sha256"]}
                result["trials"].append(records)
            comparisons = [("on-demand", "prewarm")]
            if args.include_exact:
                comparisons.extend((("on-demand", "prewarm-exact"), ("prewarm", "prewarm-exact")))
            result.update(state="complete", paired={
                f"{after}_vs_{before}": summarise(result["trials"], before, after)
                for before, after in comparisons
            })
        else:
            result["state"] = "residency_control_failed"
        assert CAPACITY.digest(checkpoint) == checkpoint_sha
    assert not lab.exists() and REPLACEMENT.sha(args.archive) == archive_sha
    result.update(scratch_removed=True, archive_unchanged=True)
    with args.output.open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
