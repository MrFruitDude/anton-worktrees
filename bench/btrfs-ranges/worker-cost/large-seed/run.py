"""Measure an isolated Btrfs donor-prefix research candidate against RC6."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import runpy
import subprocess
import tempfile
import time

MIB = 1 << 20
GIT = "/usr/bin/git"
RC6_GNU_SHA256 = "cd2c3ee219e62842382d08bf2a6a10b2267d7ae69ed32c8794a9e1e7dca09d07"
FIXTURES = {
    "large": (32, 32, 32, 32),
    "legacy": (16, 16),
    "mixed": (32, 2, 2, 2, 2),
    "guards": (32, 32, 32),
}
ORDERS = (("release", "prefix"), ("prefix", "release"))
helpers = runpy.run_path(str(Path(__file__).resolve().parents[2] / "aligned-git-pack/capacity.py"))
maps, intervals, union, overlap = (helpers[name] for name in ("maps", "intervals", "union", "overlap"))


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def measure(fn):
    start = time.perf_counter_ns()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = fn()
    elapsed = (time.perf_counter_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(wall_ms=elapsed,
                cpu_ms=(after.ru_utime - before.ru_utime + after.ru_stime - before.ru_stime) * 1000), result


def make_fixture(root, sizes, git):
    repo = root / "fixture"
    repo.mkdir()
    git(repo, "init", "-qb", "main")
    paths = []
    for index, size in enumerate(sizes):
        path = repo / f"{index:02}.bin"
        path.write_bytes(random.Random(7400 + index).randbytes(size * MIB))
        paths.append(path)
    (repo / "notes.txt").write_text("private Git checkout control\n")
    git(repo, "add", ".")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    assert git(repo, "status", "--porcelain") == ""
    return repo, paths


def trial(root, binary, fixture, arm):
    home, state, trace = (root / name for name in ("home", "state", "trace"))
    home.mkdir()
    env = dict(HOME=str(home), PATH="/usr/bin:/bin", LC_ALL="C", STRATA_HOME=str(state),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", STRATA_TRACE=str(trace),
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")

    def command(*args):
        return subprocess.run(args, env=env, check=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=45).stdout

    def git(repo, *args):
        return command(GIT, "-C", repo, *args)

    command("chattr", "+m", root)
    repo, paths = make_fixture(root, FIXTURES[fixture], git)
    expected = {path.name: sha(path) for path in paths}
    records = {}
    if fixture == "guards":
        with paths[0].open("r+b") as stream:
            value = stream.read(1)
            stream.seek(0)
            stream.write(bytes([value[0] ^ 1]))
        command("fallocate", "--punch-hole", "--keep-size",
                "--offset", str(4 * MIB), "--length", str(4 * MIB), paths[1])
        for path in paths[:2]:
            assert sha(path) != expected[path.name] and path.stat().st_size == 32 * MIB
        with paths[1].open("rb") as sparse:
            assert os.lseek(sparse.fileno(), 0, os.SEEK_HOLE) == 4 * MIB
    source_bytes = {path.name: sha(path) for path in paths}
    head = git(repo, "rev-parse", "HEAD").strip()

    def payload(tree):
        return {name: sha(tree / name) for name in expected}

    def physical(path):
        return intervals(maps(path))

    try:
        command(binary, "register", repo)
        warm, replies = measure(lambda: command(binary, "warm"))
        assert any(json.loads(line).get("warm") for line in replies.splitlines()), replies
        (manifest,) = (state / "seeds").rglob("index.sha256")
        seed = manifest.parent / "tree"
        assert payload(seed) == expected
        source_spans = {path.name: physical(path) for path in paths}
        seed_spans = {path.name: physical(seed / path.name) for path in paths}
        source_all, seed_all = ([(a, b) for ranges in m.values() for a, b in ranges]
                                for m in (source_spans, seed_spans))
        for path in paths:
            prior = source_spans[path.name]
            private = seed_spans[path.name]
            records[path.name] = dict(logical_bytes=path.stat().st_size, source_allocated=union(prior),
                                      seed_allocated=union(private), source_seed_shared=overlap(prior, private))
        shared = sum(r["source_seed_shared"] for r in records.values())
        assert shared <= 32 * MIB
        assert shared == overlap(source_all, seed_all)
        linked = root / "linked"
        create, _ = measure(lambda: command(binary, "dispatch", GIT, "-C", repo,
                                            "worktree", "add", "--detach", linked, "HEAD"))
        assert trace.read_text().splitlines().count("seed-hit") == 1
        assert git(linked, "rev-parse", "HEAD").strip() == head
        assert git(linked, "status", "--porcelain") == "" and payload(linked) == expected
        linked_all = [span for path in paths for span in physical(linked / path.name)]
        assert union([*seed_all, *linked_all]) == union(seed_all) == union(linked_all)
        assert payload(repo) == source_bytes
        if fixture == "guards":
            assert records["00.bin"]["source_seed_shared"] == 0
            assert records["01.bin"]["source_seed_shared"] == 0
            assert records["01.bin"]["source_allocated"] == 28 * MIB
        return dict(arm=arm, fixture=fixture, head=head, payload_sha256=expected,
                    warm=warm, create=create, private_seed_new_bytes=union([*source_all, *seed_all]) - union(source_all),
                    retained_source_seed_linked_bytes=union([*source_all, *seed_all, *linked_all]),
                    source_seed_shared_bytes=shared, per_file=records,
                    seed_hit=True, committed_bytes_and_source_isolation=True)
    finally:
        if state.exists():
            command(binary, "clear-seeds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("scratch", "release", "prefix", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--fixtures", nargs="+", choices=tuple(FIXTURES), default=tuple(FIXTURES))
    args = parser.parse_args()
    scratch = args.scratch.resolve(strict=True)
    fs = subprocess.check_output(["findmnt", "-n", "-T", scratch, "-o", "FSTYPE"], text=True).strip()
    assert fs == "btrfs" and os.statvfs(scratch).f_frsize == 4096
    binaries = {arm: getattr(args, arm).resolve(strict=True) for arm in ("release", "prefix")}
    sums = {arm: sha(path) for arm, path in binaries.items()}
    assert sums["release"] == RC6_GNU_SHA256 and sums["release"] != sums["prefix"]
    versions = {arm: subprocess.check_output([binary, "--version"], text=True).strip()
                for arm, binary in binaries.items()}
    assert set(versions.values()) == {"strata-worktrees 0.2.0-rc.6"}
    result = dict(status="RUNNING", base="a483149a6e696d76bbc95dd9cfcd1e3b5a7850b9",
                  filesystem=fs, kernel=os.uname().release,
                  git=subprocess.check_output([GIT, "--version"], text=True).strip(),
                  orders=ORDERS, binary_sha256=sums, versions=versions, trials=[])

    def save():
        temporary = args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, indent=2) + "\n")
        temporary.replace(args.output)

    save()
    for fixture in args.fixtures:
        for block, order in enumerate(ORDERS, 1):
            for arm in order:
                with tempfile.TemporaryDirectory(dir=scratch, prefix="large-seed-") as root:
                    row = trial(Path(root), binaries[arm], fixture, arm)
                result["trials"].append(dict(block=block, **row))
                save()
                print(fixture, block, arm, row["warm"]["wall_ms"], row["source_seed_shared_bytes"], flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
