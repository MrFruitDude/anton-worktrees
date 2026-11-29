"""Discover stock packaged T3 checkouts using only the two watched directories."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from t3_background import descriptor_snapshot, fixture, git, t3_server, tracked_snapshot, unique_extent_bytes


def trial(args, base):
    home, tmp, projects = (base / name for name in ("home", "tmp", "projects"))
    for directory in (home, tmp, projects):
        directory.mkdir()
    env = dict(HOME=str(home), PATH=os.defpath, LANG="C", LC_ALL="C", TMPDIR=str(tmp),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, DO_NOT_TRACK="1",
               STRATA_HOME=str(base / "state"), SHELL="/bin/sh")
    repo = projects / "project"
    files = [Path(f"d{i % 32}") / f"f{i}" for i in range(32)]
    fixture(repo, len(files), 128 * 1024, env["PATH"])

    def anton(*command):
        result = subprocess.run([args.binary, *command], env=env, check=True,
                                capture_output=True, text=True, timeout=45)
        if result.stderr:
            raise ValueError(result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    with t3_server(args, base, repo, env) as (version, create):
        trees = [repo] + [create("main", f"agent-{i}") for i in range(12)]
        watched = base / "profile" / "worktrees"
        assert all(len(tree.relative_to(watched).parts) == 2 for tree in trees[1:])
        assert all(not git(env, tree, "status", "--porcelain") for tree in trees)
        with (trees[1] / files[0]).open("r+b") as staged:
            staged.write(b"staged")
        git(env, trees[1], "add", files[0])
        with (trees[2] / files[1]).open("r+b") as unstaged:
            unstaged.write(b"unstaged")
        private = trees[3] / "private.txt"
        private.write_bytes(b"untracked")
        for i in range(192):
            (watched / "other-projects" / str(i)).mkdir(parents=True)
        for path in (watched, projects):
            anton("watch", path)
        assert anton("status")[0]["registered"] == {}
        measured = [tree / path for tree in trees for path in files]
        before = unique_extent_bytes(measured)
        reference = [tracked_snapshot(tree, files, env) for tree in trees]
        reports = []
        with (trees[-1] / files[-1]).open("r+b") as handle:
            held = descriptor_snapshot(handle, trees[-1] / files[-1])
            for tick in range(1, 49):
                reports.extend(anton("maintain"))
                if reports and reports[-1]["status"] == "complete":
                    break
            else:
                raise RuntimeError("worker did not finish")
            assert anton("status")[0]["registered"] == {str(repo / ".git"): str(repo)}
            assert [tracked_snapshot(tree, files, env) for tree in trees] == reference
            assert private.read_bytes() == b"untracked"
            assert descriptor_snapshot(handle, trees[-1] / files[-1]) == held
            after = unique_extent_bytes(measured)
            assert after < before
            handle.seek(0)
            handle.write(b"private edit")
            handle.flush()
            assert (trees[-1] / files[-1]).read_bytes().startswith(b"private edit")
            assert all(not (tree / files[-1]).read_bytes().startswith(b"private edit")
                       for tree in trees[:-1])
    return dict(t3_version=version, binary_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                linked_worktrees=len(trees) - 1, files_per_worktree=len(files), bytes_per_file=128 * 1024,
                background_ticks=tick, reports=reports, unique_tracked_data_bytes_before=before,
                unique_tracked_data_bytes_after=after, tracked_data_ratio=before / after,
                git_snapshot_sha256=hashlib.sha256(json.dumps(reference, sort_keys=True).encode()).hexdigest(),
                automatic_enrollment=True, git_index_branch_status_and_bytes_preserved=True,
                held_descriptor_preserved=True, private_write_isolated=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "t3", "scratch", "output"):
        p.add_argument("--" + name, required=True, type=Path)
    p.add_argument("--node", type=Path, default=shutil.which("node"))
    args = p.parse_args()
    args.binary, args.t3 = args.binary.resolve(strict=True), args.t3.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve(), prefix="anton-t3-") as folder:
        result = trial(args, Path(folder))
    args.output.write_text(json.dumps(result, indent=2) + "\n")
