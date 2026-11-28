#!/usr/bin/env python3
"""Compare the APFS footprint of real Git linked worktrees."""

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time


PROJECT = Path(__file__).resolve().parents[1]
METHODS = ("stock", "legacy", "strata")
GIB = 1 << 30


def run(*args, env=None):
    result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        sys.stderr.write(result.stderr.decode(errors="replace"))
        result.check_returncode()
    return result.stdout


def git(repo, *args, env):
    return run("git", "-C", repo, *args, env=env)


def fixture(path, env):
    path.mkdir()
    git(path, "init", "--quiet", "--initial-branch=main", env=env)
    git(path, "config", "user.name", "Benchmark", env=env)
    git(path, "config", "user.email", "benchmark@example.invalid", env=env)
    for package in range(24):
        directory = path / "src" / f"package-{package:02}"
        directory.mkdir(parents=True)
        for part in range(32):
            lines = [f"# Synthetic source {package}/{part}\n"]
            for item in range(24):
                value = hashlib.sha256(f"{package}/{part}/{item}".encode()).hexdigest()[:24]
                lines.append(f"item_{item:02} = '{value}'\n")
            (directory / f"part-{part:02}.py").write_text("".join(lines), encoding="utf-8")

    assets = path / "assets"
    assets.mkdir()
    for number in range(112):
        size = 4 << 20 if number < 16 else 512 << 10
        payload = hashlib.shake_256(f"Strata APFS benchmark asset {number}".encode())
        (assets / f"asset-{number:03}.dat").write_bytes(payload.digest(size))

    (path / "run.sh").write_bytes(b"#!/bin/sh\nprintf '%s\\n' 'synthetic fixture'\n")
    (path / "run.sh").chmod(0o755)
    (path / "run-link").symlink_to("run.sh")
    git(path, "add", ".", env=env)
    git(path, "commit", "--quiet", "-m", "Synthetic APFS benchmark fixture", env=env)
    oid = git(path, "rev-parse", "HEAD", env=env).strip().decode()
    index = git(path, "ls-files", "--stage", "-z", env=env)
    paths = [os.fsdecode(row.partition(b"\t")[2]) for row in index.split(b"\0") if row]
    manifest = {name: signature(path / name) for name in paths}
    return oid, index, manifest


def signature(path):
    info = path.lstat()
    mode = stat.S_IMODE(info.st_mode)
    if stat.S_ISLNK(info.st_mode):
        return mode, info.st_size, os.readlink(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"unexpected tracked entry type: {path.name}")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return mode, info.st_size, digest.hexdigest()


def image_capacity(mount):
    info = plistlib.loads(run("diskutil", "info", "-plist", mount))
    reference = info["APFSContainerReference"]
    contents = plistlib.loads(run("diskutil", "apfs", "list", "-plist", reference))
    for container in contents["Containers"]:
        if container["ContainerReference"] == reference:
            return container["CapacityCeiling"] - container["CapacityFree"]
    raise ValueError("benchmark APFS container was not found")


def attach(image, mount):
    run("hdiutil", "attach", "-quiet", "-nobrowse", "-owners", "on", "-mountpoint", mount, image)


def detach(mount):
    for attempt in range(5):
        try:
            run("hdiutil", "detach", "-quiet", mount)
            return
        except subprocess.CalledProcessError as error:
            if error.returncode != errno.EBUSY or attempt == 4:
                raise
            time.sleep(0.25 * (attempt + 1))


def settled_capacity(image, mount):
    run("sync")
    detach(mount)
    attach(image, mount)
    return image_capacity(mount)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify(repo, destinations, seed_roots, oid, index, manifest, env):
    listing = git(repo, "worktree", "list", "--porcelain", "-z", env=env)
    registered = {os.fsdecode(row[9:]) for row in listing.split(b"\0") if row.startswith(b"worktree ")}
    require(registered == {str(tree) for tree in [repo, *destinations]}, "Git registration differs")
    check_env = dict(env, GIT_OPTIONAL_LOCKS="0")
    for tree in [repo, *destinations]:
        expected_branch = "main" if tree == repo else tree.name
        require(git(tree, "symbolic-ref", "--short", "HEAD", env=check_env).strip().decode() == expected_branch,
                "worktree branch differs")
        require(git(tree, "rev-parse", "HEAD", env=check_env).strip().decode() == oid,
                "worktree commit differs")
        require(git(tree, "ls-files", "--stage", "-z", env=check_env) == index,
                "worktree index entries differ")
        require(not git(tree, "status", "--porcelain=v1", "-z", env=check_env), "worktree unexpectedly dirty")

    for tree in [repo, *destinations, *seed_roots]:
        for name, expected in manifest.items():
            require(signature(tree / name) == expected, f"fixture mismatch for {name}")

    edited_path = "assets/asset-000.dat"
    for offset, tree in enumerate(destinations[:2], start=1):
        with (tree / edited_path).open("r+b") as handle:
            old_byte = handle.read(1)[0]
            handle.seek(0)
            handle.write(bytes([old_byte ^ offset]))
    edited = [signature(tree / edited_path) for tree in destinations[:2]]
    require(len(set(edited + [manifest[edited_path]])) == 3, "edited files were not independent")
    for tree in destinations[:2]:
        changes = git(tree, "status", "--porcelain=v1", "-z", env=check_env)
        require(changes == f" M {edited_path}\0".encode(), "edit did not appear in Git status")
    for tree in [repo, *destinations[2:], *seed_roots]:
        require(signature(tree / edited_path) == manifest[edited_path], "edit propagated to a sibling")


def measure(base, source, method, count, fixture_data, image_size_gib, env, legacy):
    base.mkdir()
    image = base / "test.sparseimage"
    mount = base / "mount"
    mount.mkdir()
    run("hdiutil", "create", "-quiet", "-size", f"{image_size_gib}g", "-fs", "APFS", "-type", "SPARSE",
        "-volname", "StrataFootprint", image)
    attach(image, mount)
    try:
        (mount / ".metadata_never_index").touch()
        (mount / ".fseventsd").mkdir(exist_ok=True)
        (mount / ".fseventsd" / "no_log").touch()
        empty = settled_capacity(image, mount)
        repo = mount / "repo"
        run("git", "clone", "--quiet", "--no-local", source, repo, env=env)
        targets = mount / "worktrees"
        targets.mkdir()
        destinations = [targets / f"topic-{number:02}" for number in range(count)]
        for destination in destinations:
            git(repo, "branch", destination.name, env=env)
        baseline = settled_capacity(image, mount)

        strata_state = mount / "private-strata-state"
        trace = base / "strata-trace"
        strata_env = dict(env, STRATA_HOME=str(strata_state), STRATA_TRACE=str(trace))
        git_binary = shutil.which("git", path=env["PATH"])
        require(git_binary is not None, "Git is missing")
        strata_cli = PROJECT / "strata.py"
        start = time.perf_counter()
        if method == "strata":
            run(sys.executable, strata_cli, "register", repo, env=strata_env)
            registered = time.perf_counter()
            warm = run(sys.executable, strata_cli, "warm", env=strata_env)
            require(json.loads(warm)["warm"], "Strata failed to build its private seed")
        additions_start = time.perf_counter()
        add_seconds = []
        for destination in destinations:
            require(not os.path.lexists(destination), "expected a missing worktree destination")
            add_start = time.perf_counter()
            if method == "stock":
                git(repo, "worktree", "add", "--", destination, destination.name, env=env)
            elif method == "legacy":
                output = run(sys.executable, legacy, repo, destination, destination.name, env=env)
                require(b"ordinary Git checkout:" not in output, "legacy producer fell back to Git")
            else:
                run(sys.executable, strata_cli, "dispatch", git_binary, "-C", repo,
                    "worktree", "add", "--", destination, destination.name, env=strata_env)
            add_seconds.append(time.perf_counter() - add_start)
        end = time.perf_counter()
        seed_roots = []
        strata_metadata = {}
        if method == "strata":
            require(trace.read_text().splitlines() == ["seed-hit"] * count, "one or more Strata adds fell back to Git")
            seed_roots = list((strata_state / "seeds").glob("*/*/*/tree"))
            require(len(seed_roots) == 1, "expected exactly one private seed")
            strata_metadata = {
                "seed_hits": count,
                "registry_seconds": round(registered - start, 6),
                "cold_seed_seconds": round(additions_start - registered, 6),
                "seed_index_bytes": (seed_roots[0].parent / "index").stat().st_size,
            }

        populated = settled_capacity(image, mount)
        verify(repo, destinations, seed_roots, *fixture_data, env)
        return {
            "method": method,
            "empty_container_bytes": empty,
            "baseline_container_bytes": baseline,
            "populated_container_bytes": populated,
            "repository_and_worktrees_bytes": populated - empty,
            "worktree_increment_bytes": populated - baseline,
            "total_creation_seconds": round(end - start, 6),
            "add_only_seconds": round(end - additions_start, 6),
            "median_add_seconds": round(statistics.median(add_seconds), 6),
            "first_add_seconds": round(add_seconds[0], 6),
            "linked_index_bytes": sum(path.stat().st_size for path in (repo / ".git/worktrees").glob("*/index")),
            "verified": True,
            **strata_metadata,
        }
    finally:
        if os.path.ismount(mount):
            detach(mount)
        image.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", type=Path, help="optional ready_worktree.py from the original prototype")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--worktrees", type=int, default=16)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if sys.platform != "darwin" or args.rounds < 1 or args.worktrees < 16:
        parser.error("requires macOS, a positive round count, and at least 16 linked worktrees")
    legacy = args.legacy.resolve(strict=True) if args.legacy else None
    methods = METHODS if legacy else ("stock", "strata")
    sources = {name: hashlib.sha256((PROJECT / name).read_bytes()).hexdigest()
               for name in ("seed.py", "strata.py")}
    if legacy:
        sources["ready_worktree.py"] = hashlib.sha256(legacy.read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory(prefix="strata-footprint-") as temporary:
        base = Path(temporary).resolve()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("GIT_", "STRATA_"))}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   XDG_CONFIG_HOME=str(base / "xdg"), LC_ALL="C")
        source = base / "source"
        date = "2020-01-01T00:00:00Z"
        fixture_data = fixture(source, dict(env, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date))
        oid, _, manifest = fixture_data
        payload_bytes = sum(entry[1] for entry in manifest.values())
        # Reserve one checkout and one packed copy for the repository itself,
        # plus a GiB for filesystem metadata and non-payload Git data.
        payload_gib = ((args.worktrees + 2) * payload_bytes + GIB - 1) // GIB
        image_size_gib = max(4, payload_gib + 1)
        results = []
        for round_number in range(args.rounds):
            shift = round_number % len(methods)
            order = methods[shift:] + methods[:shift]
            runs = []
            for method in order:
                print(f"Round {round_number + 1}: {method}", file=sys.stderr, flush=True)
                runs.append(measure(base / f"{round_number}-{method}", source, method,
                                    args.worktrees, fixture_data, image_size_gib, env, legacy))
            results.append(runs)

    report = {
        "platform": {"macos": platform.mac_ver()[0], "machine": platform.machine(),
                     "git": run("git", "--version", env=env).decode().strip(),
                     "python": platform.python_version()},
        "protocol": {
            "allocation": f"Fresh {image_size_gib} GiB sparse APFS image per arm. Container used measured after sync and detach/reattach for empty image, checked-out repo with topic refs, and populated repo including Git worktree indexes and Strata state.",
            "timing": "Sequentially invoke worktree creation, retaining all linked worktrees. Strata total includes registration and cold seed preparation, then uses strata.py dispatch. Setup, filesystem settlement and verification are untimed.",
            "verification": "All Git registrations, branch names, commit IDs, index entries, clean statuses, tracked byte hashes, modes and symlink targets checked after remount. In-place edits in two worktrees checked against anchor, siblings and private seed.",
        },
        "fixture": {"commit": oid, "tracked_entries_per_checkout": len(manifest),
                    "logical_bytes_per_checkout": payload_bytes,
                    "linked_worktrees": args.worktrees},
        "source_sha256": sources,
        "rounds": results,
    }
    encoded = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(encoded)
    else:
        sys.stdout.write(encoded)


if __name__ == "__main__":
    main()
