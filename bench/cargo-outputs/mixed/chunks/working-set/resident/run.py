"""Compare baseline and resident-page skipping against real rustc on private FUSE."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import runpy
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE.parent / "run.py"))
CAPACITY = LAB["CAPACITY"]
COMPILER = LAB["COMPILER"]
REPLACEMENT = LAB["REPLACEMENT"]
MOUNT = LAB["MOUNT"]
ORDERS = LAB["ORDER"]
SCENARIOS = ("cold", "partially-resident", "fully-resident")


def profile_bytes(value):
    return LAB["profile_size"](value)


def partial(profile):
    remaining = len(LAB["pages"](profile)) // 2 * profile["page_size"]
    result = profile | {"files": []}
    for row in profile["files"]:
        spans = []
        for start, length in row["spans"]:
            keep = min(remaining, length)
            if keep:
                spans.append((start, keep))
                remaining -= keep
        if spans:
            result["files"].append(row | {"spans": spans})
    assert remaining == 0
    return result


def warm(helper, mode, lower, socket, state, profile, probe, fail=False, off_generation=False):
    env = os.environ | {"LD_PRELOAD": str(probe)}
    env.pop("ANTON_TEST_MINCORE_FAIL", None)
    if fail:
        env["ANTON_TEST_MINCORE_FAIL"] = "1"
    generation = state["generation"] + "-foreign" if off_generation else state["generation"]
    before = MOUNT.telemetry(socket) if socket else None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic_ns()
    result = subprocess.run([helper, mode, lower, generation, profile],
                            capture_output=True, text=True, env=env, timeout=30)
    elapsed = COMPILER["elapsed"](started)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    rows = result.stderr.splitlines()
    if off_generation:
        assert result.returncode == 1 and not result.stdout and "different generation or pages" in result.stderr
    else:
        assert result.returncode == 0 and len(rows) == 1, result.stderr
    observed = json.loads(rows[-1])
    if socket:
        observed["fuse_delta"], _ = COMPILER["counters_delta"](socket, before)
    return observed | dict(wall_ms=elapsed, child_cpu_ms=1000 * (
        after.ru_utime - usage.ru_utime + after.ru_stime - usage.ru_stime
    ), exit_code=result.returncode, reported_profile_bytes=int(result.stdout) if result.stdout else 0)


def trial(args, root, state, checkpoint, scenario, arm, learned, subset, saved, subset_saved, probe,
          *, fail=False, generation_check=False):
    with LAB["independent_mount"](args, root, state["groups"], checkpoint, state["tree"]) as mounted:
        lower, socket, tree, _ = mounted
        if scenario == "cold":
            prime = None
            expected_pages = set()
        else:
            prime = subset_saved if scenario == "partially-resident" else saved
            prime_profile = subset if scenario == "partially-resident" else learned
            expected_pages = LAB["pages"](prime_profile)
        if prime is not None:
            _, priming = LAB["operation"]([args.study, "warm-exact", lower, state["generation"], prime], root, socket)
            assert priming["fuse_delta"]["bytes"] == profile_bytes(prime_profile)
        initial, initial_stats = LAB["scan"](args, root, lower, socket, state)
        seen = LAB["pages"](initial)
        assert initial_stats["cost"]["fuse_delta"]["bytes"] == 0
        if seen != expected_pages:
            return dict(setup_mismatch=dict(
                expected_pages=len(expected_pages), observed_pages=len(seen),
                missing=len(expected_pages - seen), additional=len(seen - expected_pages)
            ))
        if generation_check:
            refusal = warm(args.study, "warm-missing", lower, socket, state, saved, probe, off_generation=True)
            assert refusal["process_pread_calls"] == refusal["mincore_calls"] == refusal["fuse_delta"]["reads"] == 0
        else:
            refusal = None
        mode = "warm-exact" if arm == "on-demand" else "warm-missing"
        record = warm(args.study, mode, lower, socket, state, saved, probe, fail)
        expected_bytes = profile_bytes(learned) - profile_bytes(initial)
        assert record["reported_profile_bytes"] == profile_bytes(learned)
        assert record["mincore_calls"] == (0 if arm == "on-demand" else len(learned["files"])), record
        if arm == "on-demand" or fail:
            assert record["process_pread_bytes"] == profile_bytes(learned), record
        after, after_stats = LAB["scan"](args, root, lower, socket, state)
        missing = LAB["pages"](learned) - LAB["pages"](after)
        additional = LAB["pages"](after) - LAB["pages"](learned)
        assert after_stats["cost"]["fuse_delta"]["bytes"] == 0
        build = LAB["build"](args, root, tree, socket, state["relative"])
        # This full content read occurs after timing and counter qualification.
        assert CAPACITY.digest(tree / state["relative"]) == state["artifact_sha"]
    return dict(arm="baseline" if arm == "on-demand" else "skip-resident", initial_pages=len(expected_pages),
                final_pages=len(LAB["pages"](after)), retained_exact_profile=not missing and not additional,
                missing_after_warm=len(missing), extra_after_warm=len(additional),
                warm=record, warm_expected_missing_bytes=expected_bytes,
                compiler=build["compiler"], executable_sha256=build["executable_sha256"],
                warm_plus_compile_ms=record["wall_ms"] + build["compiler"]["wall_ms"],
                warm_plus_compile_fuse_bytes=record["fuse_delta"]["bytes"] + build["compiler"]["fuse_delta"]["bytes"],
                warm_plus_compile_fuse_reads=record["fuse_delta"]["reads"] + build["compiler"]["fuse_delta"]["reads"],
                artifact_hash_verified=True, clean_unmount_no_upper_files=True,
                wrong_generation=refusal)


def summarise(records):
    def entry(row, path):
        for key in path.split("."):
            row = row[key]
        return row

    stats = {}
    for name in ("warm.wall_ms", "warm.child_cpu_ms", "warm.process_pread_calls", "warm.process_pread_bytes",
                 "warm.fuse_delta.reads", "warm.fuse_delta.bytes", "compiler.wall_ms", "compiler.fuse_delta.bytes",
                 "warm_plus_compile_ms", "warm_plus_compile_fuse_bytes", "warm_plus_compile_fuse_reads"):
        baseline, candidate = [], []
        for pair in records:
            named = {row["arm"]: row for row in pair}
            baseline.append(entry(named["baseline"], name))
            candidate.append(entry(named["skip-resident"], name))
        differences = [b - a for a, b in zip(baseline, candidate, strict=True)]
        stats[name] = dict(baseline_median=statistics.median(baseline),
                           candidate_median=statistics.median(candidate), paired_deltas=differences,
                           paired_median_delta=statistics.median(differences))
    return stats


def native_control(args, lab, state, saved, learned, probe, source):
    projection = lab / "native"
    target = projection / state["target_artifact"]
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    result = warm(args.study, "warm-missing", projection, None, state, saved, probe)
    assert result["mincore_calls"] == 0 and result["process_pread_bytes"] == profile_bytes(learned)
    return result


def compatibility_controls(args, lab, state, checkpoint, saved, learned, probe):
    results = {}
    for mode in ("warm", "warm-exact"):
        root = lab / f"control-{mode}"
        root.mkdir()
        with LAB["independent_mount"](args, root, state["groups"], checkpoint, state["tree"]) as mounted:
            lower, sock, _, _ = mounted
            result = warm(args.study, mode, lower, sock, state, saved, probe)
            assert result["mincore_calls"] == 0
            assert result["reported_profile_bytes"] == result["process_pread_bytes"] == profile_bytes(learned)
            if mode == "warm-exact":
                assert result["fuse_delta"]["bytes"] == profile_bytes(learned)
            else:
                assert result["fuse_delta"]["bytes"] >= profile_bytes(learned)
            results[mode] = result
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "tool", "mount-binary", "study", "rustc", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve(strict=name != "output"))
    assert not args.output.exists()
    parent = os.environ.get("ANTON_SKIP_PARENT_NS")
    current = os.readlink("/proc/self/ns/mnt")
    if parent is None:
        env = os.environ | {"ANTON_SKIP_PARENT_NS": current}
        os.execvpe("unshare", ["unshare", "-Urnm", "--propagation", "private", "--",
                              sys.executable, "-B", *sys.argv], env)
    assert parent != current
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    assert REPLACEMENT.sha(args.archive) == REPLACEMENT.BASE
    assert REPLACEMENT.sha(args.inventory) == REPLACEMENT.INVENTORY
    _, _, selected, group_count = COMPILER["inventory_rows"](args.inventory)
    tree, relative, artifact, donor = selected
    assert REPLACEMENT.sha(donor) == artifact["sha256"]
    groups = json.loads(args.inventory.read_text())["groups"]
    state = dict(tree=tree, relative=relative, target_artifact=Path(relative).relative_to("target").as_posix(),
                 groups=group_count, candidate_files=len(groups[tree]["files"]), artifact_sha=artifact["sha256"])
    result = dict(archive_sha256=REPLACEMENT.BASE, inventory_sha256=REPLACEMENT.INVENTORY, kernel=os.uname().release,
                  rustc=CAPACITY.command(args.rustc, "-vV").splitlines(), host_fs=COMPILER["filesystem"](args.scratch),
                  runner_sha256=CAPACITY.digest(Path(__file__)), io_probe_sha256=CAPACITY.digest(HERE / "io-probe.c"),
                  helper_verbs=["warm-exact", "warm-missing"],
                  helper_source_sha256=CAPACITY.digest(HERE.parent / "src" / "main.rs"),
                  binaries={key: REPLACEMENT.sha(getattr(args, key))
                            for key in ("study", "rustc", "tool", "mount_binary")}, scenarios={})
    with tempfile.TemporaryDirectory(prefix="anton-skip-test-", dir=args.scratch) as tmp:
        lab = Path(tmp)
        probe = lab / "io-probe.so"
        subprocess.run(["cc", "-shared", "-fPIC", "-O2", HERE / "io-probe.c", "-o", probe, "-ldl"],
                       check=True, timeout=30)
        layers, manifest, checkpoint = (lab / name for name in ("seed-layers", "empty.json", "seed.side"))
        layers.mkdir()
        manifest.write_text("[]")
        seed = json.loads(CAPACITY.command(args.tool, "pack", args.archive, layers, manifest, checkpoint))
        assert seed["files"] == 0
        side_sha = CAPACITY.digest(checkpoint)
        state["generation"] = hashlib.sha256(f"{REPLACEMENT.BASE}:{side_sha}:{tree}:{artifact['sha256']}".encode()).hexdigest()
        learned, saved, training = LAB["train"](args, lab, state, checkpoint)
        assert training["valid"] and len(learned["files"]) == 1
        result["training"] = training
        subset = partial(learned)
        subset_saved = lab / "partial.json"
        subset_saved.write_text(json.dumps(subset))
        assert 0 < profile_bytes(subset) < profile_bytes(learned)
        for scenario in SCENARIOS:
            pairs, excluded = [], []
            for index, order in enumerate(ORDERS):
                pair = []
                for arm in order:
                    root = lab / "trial"
                    for attempt in range(1, 5):
                        root.mkdir()
                        row = trial(args, root, state, checkpoint, scenario, arm, learned, subset, saved,
                                    subset_saved, probe, generation_check=(scenario == "cold" and index == 0 and arm == "prewarm"))
                        shutil.rmtree(root)
                        if "setup_mismatch" not in row:
                            break
                        excluded.append(dict(pair=index + 1, arm=arm, attempt=attempt, **row))
                    assert "setup_mismatch" not in row, excluded
                    assert row["executable_sha256"] == training["compiler"]["executable_sha256"]
                    pair.append(row)
                pairs.append(pair)
            result["scenarios"][scenario] = dict(pairs=pairs, summary=summarise(pairs), excluded_before_timing=excluded)
            print(scenario, "complete", flush=True)
        root = lab / "injected"
        root.mkdir()
        result["injected_mincore_failure"] = trial(
            args, root, state, checkpoint, "fully-resident", "prewarm", learned, subset, saved,
            subset_saved, probe, fail=True,
        )
        assert "setup_mismatch" not in result["injected_mincore_failure"], result["injected_mincore_failure"]
        result["native_non_fuse"] = native_control(args, lab, state, saved, learned, probe, donor)
        result["existing_verbs"] = compatibility_controls(args, lab, state, checkpoint, saved, learned, probe)
        assert CAPACITY.digest(checkpoint) == side_sha
    assert not lab.exists() and REPLACEMENT.sha(args.archive) == REPLACEMENT.BASE
    result.update(state="complete", scratch_removed=True, archive_unchanged=True)
    with args.output.open("x") as output:
        json.dump(result, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
