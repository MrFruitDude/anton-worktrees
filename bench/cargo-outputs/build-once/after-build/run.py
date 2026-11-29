"""Measure post-build reflink harvest of one Cargo registry unit."""
import argparse
import json
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import cache_trial as trial

ORDERS = (("stock", "sccache", "harvest"), ("harvest", "sccache", "stock"))


def select(records):
    unit, = [row for row in records if row["reason"] == "compiler-artifact"
             and row["target"]["name"] == "memchr"]
    assert unit["package_id"] == "registry+https://github.com/rust-lang/crates.io-index#memchr@2.8.3"
    assert unit["target"]["kind"] == ["lib"] and unit["executable"] is None and not unit["fresh"]
    return unit


def harvest(a_target, b_target, records, source_lib):
    started = time.monotonic_ns()
    unit = select(json.loads(line) for line in records.splitlines())
    files = [Path(name) for name in unit["filenames"]]
    assert set(p.suffix for p in files) == {".rlib", ".rmeta"}
    assert source_lib in files
    out = source_lib.parent
    directory = out.parent
    key = directory.name
    assert re.fullmatch(r"[0-9a-f]{16}", key)
    relative = directory.relative_to(a_target)
    assert relative == Path("debug/build/memchr") / key and out.name == "out"
    assert all(p.parent == out for p in files)
    fingerprint = directory / "fingerprint"
    files.extend(fingerprint / basename for basename in
                 ("dep-lib-memchr", "lib-memchr"))
    assert not b_target.exists()
    for src_folder in (out, fingerprint):
        dst_folder = b_target / src_folder.relative_to(a_target)
        dst_folder.mkdir(parents=True)
        members = [p for p in files if p.parent == src_folder]
        assert all(p.is_file() and not p.is_symlink() for p in members)
        trial.output(["cp", "-a", "--reflink=always", *members, dst_folder], cwd=b_target, env={
            "PATH": "/usr/bin:/bin", "LC_ALL": "C"
        })
    checks = []
    for source in files:
        target = b_target / source.relative_to(a_target)
        assert not source.samefile(target)
        source_hash = trial.digest(source)
        assert source_hash == trial.digest(target)
        assert source.stat().st_mtime_ns == target.stat().st_mtime_ns
        checks.append({"relative": str(source.relative_to(a_target)), "bytes": source.stat().st_size,
                       "sha256": source_hash, "inodes": [source.stat().st_ino, target.stat().st_ino]})
    assert len([p for p in b_target.rglob("*") if p.is_file()]) == len(files)
    return {"wall_ms": (time.monotonic_ns() - started) / 1e6, "package_id": unit["package_id"],
            "files": checks, "library": str(source_lib.relative_to(a_target))}


def verify(row, policy):
    checks = row["checks"]
    assert checks["initial_values"] == ["11 1", "11 1"]
    assert checks["initial_executable_inodes_distinct"] and checks["library_inodes_distinct"]
    assert checks["after_concurrent_edits"] == checks["after_b_recheck"] == ["12 1", "13 1"]
    assert checks["b_runs_after_a_clean"] == checks["b_after_rebuild"] == "13 1"
    assert all(row["b_after_clean"]["fresh"].values())
    assert row["a"]["fresh"] == {"memchr": False, "leaf": False, "app": False}
    assert row["b"]["fresh"] == {"memchr": policy == "harvest", "leaf": False, "app": False}


class CorruptionObserved(Exception):
    pass


def run_harvest(root, cargo, registry, corrupted=False):
    original_build = trial.build
    original_measure = trial.measure
    observation = {}
    captured = []
    initial = True

    def capture(cmd, cwd, env):
        metrics, data = original_measure(cmd, cwd, env)
        if initial and cmd[:2] == ["cargo", "build"]:
            captured.append(data)
        return metrics, data

    def build(tree, env, package=None):
        nonlocal initial
        if initial:
            assert tree.name == "a" and package is None
            metrics, library = original_build(tree, env, package)
            initial = False
            records = captured.pop()
            if corrupted:
                original_hash = trial.digest(library)
                before = library.stat()
                with library.open("r+b") as stream:
                    stream.write(b"BAD AR!!")
                    stream.flush()
                    os.fsync(stream.fileno())
                observation["corruption"] = {"before_sha256": original_hash,
                                              "after_sha256": trial.digest(library),
                                              "mtime_changed": library.stat().st_mtime_ns != before.st_mtime_ns}
            observation["harvest"] = harvest(tree / "target", tree.parent / "b/target", records, library)
            return metrics, library
        if corrupted and tree.name == "b":
            cmd = ["cargo", "build", "--offline", "--locked", "--message-format=json"]
            outcome = subprocess.run(cmd, cwd=tree, env=env, capture_output=True, text=True, timeout=30)
            data = [json.loads(line) for line in outcome.stdout.splitlines()]
            memchr, = [row for row in data if row["reason"] == "compiler-artifact"
                       and row["target"]["name"] == "memchr"]
            observation["cargo_result"] = {"status": outcome.returncode, "memchr_fresh": memchr["fresh"],
                                           "diagnostics": [row["message"]["message"] for row in data
                                                           if row["reason"] == "compiler-message"],
                                           "stderr": outcome.stderr,
                                           "output_exists": (tree / "target/debug/app").exists()}
            assert memchr["fresh"] and outcome.returncode != 0
            raise CorruptionObserved
        return original_build(tree, env, package)

    with patch.object(trial, "build", build), patch.object(trial, "measure", capture):
        try:
            row = trial.study(root, cargo, registry, "stock")
        except CorruptionObserved:
            assert corrupted
            return observation
    row.update(observation, policy="harvest")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cargo", "registry", "sccache", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    cargo = args.cargo.resolve(strict=True)
    version = subprocess.check_output([cargo, "-V"], text=True).strip()
    assert version.startswith("cargo 1.100.1")
    assert subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", HERE], text=True).strip() == "btrfs"
    sccache_path = HERE.parent / "sccache/results.json"
    sccache = json.loads(sccache_path.read_text())
    identity = trial.digest(HERE.parent / "cache_trial.py")
    assert sccache["state"] == "complete" and sccache["cargo"] == version and sccache["fixture_sha256"] == identity
    sccache_binary = args.sccache.resolve(strict=True)
    assert trial.digest(sccache_binary) == sccache["binary_sha256"]
    sccache_runner = HERE.parent / "sccache/run.py"
    assert trial.digest(sccache_runner) == sccache["runner_sha256"]
    spec = importlib.util.spec_from_file_location("sccache_control", sccache_runner)
    control = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    rows = {"state": "running", "sccache_binary_sha256": trial.digest(sccache_binary), "cargo": version, "fixture_sha256": identity,
            "runner_sha256": trial.digest(Path(__file__)), "sccache_control_sha256": trial.digest(sccache_path), "orders": ORDERS, "runs": []}

    def save():
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(rows, indent=2) + "\n")
        tmp.replace(args.output)

    save()
    try:
        for block, order in enumerate(ORDERS, 1):
            for policy in order:
                with tempfile.TemporaryDirectory(prefix="fixture-", dir=HERE) as temp:
                    root = Path(temp)
                    if policy == "harvest":
                        row = run_harvest(root, cargo, args.registry)
                    elif policy == "sccache":
                        row = control.with_sccache(root, cargo, args.registry, sccache_binary)
                        cold = row["a"]["sccache_stats_after"]["stats"]
                        warm = row["b"]["sccache_stats_after"]["stats"]
                        assert cold["cache_hits"]["counts"].get("Rust", 0) == 0
                        assert warm["cache_hits"]["counts"].get("Rust", 0) == 1
                        assert cold["cache_misses"]["counts"].get("Rust", 0) == warm["cache_misses"]["counts"].get("Rust", 0) == 1
                    else:
                        row = trial.study(root, cargo, args.registry, policy)
                    verify(row, policy)
                    measured = row["a"]["wall_ms"] + row["b"]["wall_ms"] + row.get("harvest", {}).get("wall_ms", 0)
                    row.update(block=block, measured_total_ms=round(measured, 2))
                    rows["runs"].append(row)
                    save()
                    print(block, policy, row["a"]["wall_ms"], row["b"]["wall_ms"], round(measured, 2), flush=True)
        with tempfile.TemporaryDirectory(prefix="tamper-", dir=HERE) as temp:
            rows["corruption"] = run_harvest(Path(temp), cargo, args.registry, corrupted=True)
        rows["state"] = "complete"
    except BaseException as exc:
        rows["state"] = "failed"
        rows["error"] = str(exc)
        raise
    finally:
        save()


if __name__ == "__main__":
    main()
