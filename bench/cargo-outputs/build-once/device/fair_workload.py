"""The original Cargo workload with matched artifact checks outside measured phases."""
from contextlib import contextmanager
import concurrent.futures
import hashlib
import os
from pathlib import Path
import time

import cache_trial as fixture

CRATE = fixture.CRATE


def study(work, cargo, registry, policy, count, sample, flush, used, extent_map):
    from device_io import delta

    rows = {}
    excluded = []
    stamp = time.monotonic()
    baseline = sample()
    allocation = {"empty": used()}

    @contextmanager
    def phase(name, verify=False):
        begin = sample()
        start = time.monotonic()
        yield
        elapsed = time.monotonic() - start
        rows[name] = {"io": delta(begin, sample()), "wall_ms": round(elapsed * 1000, 2)}
        if verify:
            excluded.append(name)

    def hash_no_atime(file):
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOATIME), "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    env = dict(PATH=f'{cargo.parent}:{os.environ["PATH"]}', HOME=str(work/'home'),
               CARGO_HOME=str(work/'cargo-home'), GIT_CONFIG_GLOBAL='/dev/null',
               GIT_CONFIG_NOSYSTEM='1', LANG='C', LC_ALL='C')
    source = work / "source"
    trees = [work / chr(ord("a") + i) for i in range(count)]
    seed = work / "seed"

    def command(*args, cwd=work, local=env):
        return fixture.output(list(args), cwd, local)

    def leaf(tree, number):
        fixture.write(tree/'leaf/src/lib.rs', f'pub fn value() -> usize {{ {number} }}\n')

    def product(tree):
        return tree/'target/debug/app'

    def private(tree):
        return dict(env, CARGO_BUILD_BUILD_DIR=str(tree/'target'))

    def values():
        return [command(product(t), cwd=t) for t in trees]

    with phase("source_open"):
        work.mkdir()
        fixture.stage_cache(registry, work/'cargo-home')
        command("git", "init", "-q", "-b", "main", source)
        fixture.write(source/'Cargo.toml',
                      '[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n[dependencies]\n'
                      'memchr="=2.8.3"\nleaf={path="leaf"}\n')
        fixture.write(source/'leaf/Cargo.toml', '[package]\nname="leaf"\nversion="0.1.0"\nedition="2021"\n')
        leaf(source, 11)
        fixture.write(source/'src/main.rs',
                      'fn main(){println!("{} {}",leaf::value(),memchr::memchr(98,b"abc").unwrap());}\n')
        fixture.write(source/'.gitignore', '/target/\n')
        command("cargo", "generate-lockfile", "--offline", cwd=source)
        command("git", "add", ".", cwd=source)
        command("git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "fixture", cwd=source)
        for tree in trees:
            command("git", "worktree", "add", "-q", "--detach", tree, "HEAD", cwd=source)

    seed_lib = None
    with phase("seed_prep"):
        if policy == "seed":
            prep, seed_lib = fixture.build(source, dict(env, CARGO_BUILD_BUILD_DIR=str(seed)), package=CRATE)
            assert prep["fresh"] == {CRATE: False}
        else:
            prep = None
    first = {}
    paths = {}
    clones = {}
    for tree in trees:
        with phase(f"clone_{tree.name}"):
            if seed_lib:
                clones[tree.name], _ = fixture.measure(
                    ["cp", "-a", "--reflink=always", seed, tree/"target"], work, env)
        with phase(f"build_{tree.name}"):
            first[tree.name], paths[tree.name] = fixture.build(tree, private(tree))
        assert first[tree.name]["fresh"] == {
            CRATE: bool(seed_lib), "leaf": False, "app": False,
        }

    with phase("launch_initial"):
        initial = values()
        assert initial == ["11 1"] * count
    with phase("edits_and_rebuilds"):
        for index, tree in enumerate(trees):
            leaf(tree, 12 + index)
        with concurrent.futures.ThreadPoolExecutor(count) as pool:
            jobs = {t.name: pool.submit(fixture.build, t, private(t)) for t in trees}
            edits = {name: task.result()[0] for name, task in jobs.items()}
        after_edits = values()
        assert after_edits == [f"{12 + i} 1" for i in range(count)]
    with phase("recheck_and_status"):
        b = trees[1]
        recheck, _ = fixture.build(b, private(b))
        assert values() == after_edits
        status = [command("git", "status", "--porcelain", cwd=tree) for tree in trees]
        assert status == ["M leaf/src/lib.rs"] * count

    with phase("flush_before_clean"):
        flush()
        allocation["both_targets" if count == 2 else "all_targets"] = used()

    # Keep the two clean phases equivalent. The A artifact must be checked before
    # cleaning A, so checksum all live copies here and omit this phase from totals.
    with phase("artifact_proof", verify=True):
        artifacts = {
            name: {"sha256": hash_no_atime(path), "inode": path.stat().st_ino,
                   "extents": extent_map(path)} for name, path in paths.items()
        }
        assert len({value["sha256"] for value in artifacts.values()}) == 1
        assert len({value["inode"] for value in artifacts.values()}) == count
        assert len({product(tree).stat().st_ino for tree in trees}) == count
        if seed_lib:
            artifacts["seed"] = {"sha256": hash_no_atime(seed_lib), "inode": seed_lib.stat().st_ino,
                                 "extents": extent_map(seed_lib)}
            assert all(artifacts[t]["sha256"] == artifacts["seed"]["sha256"]
                       and artifacts[t]["inode"] != artifacts["seed"]["inode"]
                       and artifacts[t]["extents"] == artifacts["seed"]["extents"] for t in paths)
            assert all(extent[3] & 0x2000 for extent in artifacts["seed"]["extents"])
        else:
            assert len({artifacts[t]["extents"][0][1] for t in paths}) == count

    with phase("clean_a"):
        command("cargo", "clean", "--offline", cwd=trees[0], local=private(trees[0]))
        assert not (trees[0]/"target").exists()
    with phase("after_clean_rebuild"):
        assert command(product(b), cwd=b) == "13 1"
        post_clean, _ = fixture.build(b, private(b))
        assert command(product(b), cwd=b) == "13 1"
    with phase("flush_end"):
        flush()
        allocation["end"] = used()

    full = delta(baseline, sample())
    proof = {key: sum(rows[p]["io"][key] for p in excluded) for key in full}
    native = {key: full[key] - proof[key] for key in full}
    wall = (time.monotonic() - stamp) * 1000 - sum(rows[p]["wall_ms"] for p in excluded)
    return dict(phases=rows, allocation=allocation, total_btrfs_io=native,
                proof_only_btrfs_io=proof, full_btrfs_io=full, wall_ms=round(wall, 2),
                seed_prep=prep, initial=first, clones=clones, edits=edits,
                recheck=recheck, post_clean=post_clean, artifacts=artifacts,
                initial_values=initial, edited_values=after_edits, status=status)
