#!/usr/bin/env python3
"""Check simultaneous native source and accelerated checkout edits."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from t3_builtin_cache import apfs_stream


def run(binary, fixture, root):
    repo, first, repeat, state = (root / name for name in ("repo", "first", "repeat", "state"))
    home, shim = root / "home", root / "shim"
    home.mkdir()
    shim.mkdir()
    (shim / "git").symlink_to(binary)
    git = "/opt/homebrew/bin/git"
    env = dict(HOME=str(home), STRATA_HOME=str(state), LANG="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin")
    trace = root / "trace"
    dispatch = dict(env, PATH=f"{shim}:{env['PATH']}", STRATA_TRACE=str(trace))

    def command(*argv, source_env=env):
        return subprocess.check_output(argv, timeout=40, env=source_env, stderr=subprocess.PIPE)

    def native(path, *argv):
        return command(git, "-C", path, *argv)

    command(git, "clone", "--quiet", "--no-local", fixture, repo)
    command(binary, "register", repo)
    try:
        for branch, destination in (("first", first), ("repeat", repeat)):
            native(repo, "branch", branch, "HEAD")
            command(shim / "git", "-C", repo, "worktree", "add", "--", destination, branch,
                    source_env=dispatch)
            if branch == "first":
                assert not trace.exists()
                reports = [json.loads(line) for line in command(binary, "warm").splitlines()]
                assert any(line.get("requested_warm") is True for line in reports)
        assert trace.read_text().splitlines() == ["seed-hit"]
        digest, = state.glob("seeds/*/rust-v1/*/*/index.sha256")
        seed = digest.parent / "tree"
        path = "pnpm-lock.yaml"
        original = (repo / path).read_bytes()
        original_id = apfs_stream(repo / path)[0]
        assert original_id == apfs_stream(seed / path)[0] == apfs_stream(repeat / path)[0]
        assert apfs_stream(first / path)[0] != original_id
        barrier = Barrier(2)

        def edit(tree, delta):
            target = tree / path
            with target.open("r+b") as stream:
                barrier.wait(timeout=10)
                stream.write(bytes([original[0] ^ delta]))
            assert target.read_bytes() == bytes([original[0] ^ delta]) + original[1:]
            assert native(tree, "status", "--porcelain=v1", "-z") == b" M pnpm-lock.yaml\0"

        with ThreadPoolExecutor(max_workers=2) as pool:
            work = [pool.submit(edit, repo, 1), pool.submit(edit, repeat, 2)]
            for item in work:
                item.result(timeout=15)
        assert (seed / path).read_bytes() == (first / path).read_bytes() == original
        for tree in (repo, repeat):
            native(tree, "restore", "--", path)
            assert (tree / path).read_bytes() == original
            assert not native(tree, "status", "--porcelain=v1", "-z")
        assert (seed / path).read_bytes() == (first / path).read_bytes() == original
        return {"git": command(git, "--version").decode().strip(), "file_bytes": len(original),
                "first_native_miss": True, "verified_seed_hit": True,
                "source_seed_repeat_same_clone_id_before": True, "concurrent_writes": 2,
                "native_git_detected_both_edits": True, "first_and_seed_unchanged": True,
                "restored_clean": True}
    finally:
        command(binary, "clear-seeds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="concurrent-edits-") as temporary:
        result = run(args.binary.resolve(), args.fixture.resolve(), Path(temporary).resolve())
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
