"""Measure Btrfs background sharing of retained stock T3 worktrees."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import urllib.request

from t3_rpc import ROOT, fixture

sys.path.insert(0, str(ROOT))
from linux_bench import unique_extent_bytes
from linux_worker import scan


FILES = 128
FILE_BYTES = 192 * 1024
REVISIONS = 4
FILES_PER_REVISION = 4
TREES_PER_REVISION = 3
BUDGET = dict(max_files=2048, max_bytes=128 << 20, max_indexes=2)


def git(env, repo, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", repo, *args], env=env
    )


@contextmanager
def t3_server(args, base, repo, env):
    profile = base / "profile"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (base / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [args.t3, "--host", "127.0.0.1", "--port", str(port),
             "--base-dir", profile, "--no-browser", "--auto-bootstrap-project-from-cwd",
             "--log-level", "error"],
            cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True,
        )
    try:
        endpoint = f"http://127.0.0.1:{port}/.well-known/t3/environment"
        for _ in range(200):
            if server.poll() is not None:
                raise RuntimeError("isolated T3 server exited before becoming ready")
            try:
                with urllib.request.urlopen(endpoint, timeout=1) as response:
                    version = json.load(response)["serverVersion"]
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("isolated T3 server never became ready")
        token = subprocess.check_output(
            [args.t3, "auth", "session", "issue", "--base-dir", profile,
             "--scope", "source-control:write", "--scope", "filesystem:read",
             "--ttl", "15m", "--token-only"],
            env=env, text=True,
        ).strip()

        def create(ref, branch):
            payload = dict(cwd=str(repo), refName=ref, newRefName=branch, path=None)
            result = json.loads(subprocess.check_output(
                [args.node, ROOT / "bench/rpc.mjs"], env=env, text=True,
                input=json.dumps(dict(port=port, token=token, tag="vcs.createWorktree", payload=payload)),
            ))
            if result["_tag"] != "Success":
                raise RuntimeError("isolated T3 worktree creation failed")
            checkout = Path(result["value"]["worktree"]["path"]).resolve(strict=True)
            if not checkout.is_relative_to(profile):
                raise RuntimeError("fixture checkout escaped the temporary T3 profile")
            return checkout

        yield version, create
    finally:
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait()


def change(path, offset, data):
    with path.open("r+b") as handle:
        handle.seek(offset)
        handle.write(data)


def tracked_snapshot(tree, paths, env):
    contents = hashlib.sha256()
    for rel in paths:
        contents.update(rel.as_posix().encode() + b"\0")
        contents.update(hashlib.sha256((tree / rel).read_bytes()).digest())
    if not (tree / "link").is_symlink():
        raise AssertionError("tracked symlink changed type")
    symlink = os.readlink(tree / "link")
    contents.update(b"link\0" + os.fsencode(symlink))
    return {
        "branch": git(env, tree, "branch", "--show-current").decode().strip(),
        "commit": git(env, tree, "rev-parse", "HEAD").decode().strip(),
        "porcelain": git(env, tree, "status", "--porcelain=v1", "-z").decode().split("\0")[:-1],
        "staged_index_sha256": hashlib.sha256(
            git(env, tree, "ls-files", "--stage", "-z")
        ).hexdigest(),
        "tracked_contents_sha256": contents.hexdigest(),
        "symlink_target": symlink,
    }


def descriptor_snapshot(handle, path):
    descriptor = os.fstat(handle.fileno())
    named = path.stat()
    if (descriptor.st_dev, descriptor.st_ino) != (named.st_dev, named.st_ino):
        raise AssertionError("a held descriptor no longer points to its original pathname")
    return descriptor.st_dev, descriptor.st_ino, hashlib.sha256(
        os.pread(handle.fileno(), descriptor.st_size, 0)
    ).digest()


def trial(args, base):
    git_path = args.git.absolute()
    if git_path.name != "git" or not git_path.is_file() or not os.access(git_path, os.X_OK):
        raise ValueError("--git must point to an executable named git")
    native_path = os.pathsep.join(dict.fromkeys([str(git_path.parent), "/usr/bin", "/bin"]))
    home, tmp = base / "home", base / "tmp"
    home.mkdir()
    tmp.mkdir()
    env = dict(
        HOME=str(home), PATH=native_path, LANG="C", LC_ALL="C", TMPDIR=str(tmp),
        GIT_CONFIG_NOSYSTEM="1", DO_NOT_TRACK="1", SHELL="/bin/sh",
    )
    repo = base / "project"
    fixture(repo, FILES, FILE_BYTES, native_path)
    paths = [Path(f"d{i % 32}") / f"f{i}" for i in range(FILES)]
    rng = random.Random(502)
    refs = ["fixture-v0"]
    git(env, repo, "branch", refs[0])
    for rev in range(1, REVISIONS):
        for index in range(rev * FILES_PER_REVISION, (rev + 1) * FILES_PER_REVISION):
            change(repo / paths[index], 16 * 1024, rng.randbytes(8 * 1024))
        git(env, repo, "add", "-u")
        git(env, repo, "-c", "user.name=Fixture", "-c", "user.email=bench@example.invalid",
            "commit", "-qm", f"fixture revision {rev}")
        refs.append(f"fixture-v{rev}")
        git(env, repo, "branch", refs[-1])

    checkouts, creation = [repo], []
    with t3_server(args, base, repo, env) as (version, create):
        for ref in refs:
            for _ in range(TREES_PER_REVISION):
                index = len(checkouts) - 1
                branch = f"retained-{index:02}"
                started = time.perf_counter()
                tree = create(ref, branch)
                creation.append(time.perf_counter() - started)
                if git(env, tree, "branch", "--show-current").strip() != branch.encode():
                    raise AssertionError("T3 created the wrong branch")
                if git(env, tree, "rev-parse", "HEAD") != git(env, repo, "rev-parse", ref):
                    raise AssertionError("T3 created the wrong revision")
                if git(env, tree, "status", "--porcelain=v1"):
                    raise AssertionError("T3 checkout did not start clean")
                checkouts.append(tree)

    for index, tree in enumerate(checkouts[1:]):
        change(tree / paths[32 + index], 32 * 1024, rng.randbytes(4096))
        staged = paths[64 + index]
        change(tree / staged, 48 * 1024, rng.randbytes(4096))
        git(env, tree, "add", staged)
        (tree / "private.txt").write_bytes(rng.randbytes(4096))

    measured = [tree / path for tree in checkouts for path in paths]
    before = unique_extent_bytes(measured)
    baseline = [tracked_snapshot(tree, paths, env) for tree in checkouts]
    if baseline[0]["porcelain"] or any(len(row["porcelain"]) != 3 for row in baseline[1:]):
        raise AssertionError("fixture did not retain the intended Git changes")
    if len({row["commit"] for row in baseline}) != REVISIONS:
        raise AssertionError("fixture did not retain all committed revisions")
    private = [(tree / "private.txt").read_bytes() for tree in checkouts[1:]]
    slices = []
    with ExitStack() as stack:
        held_paths = [tree / paths[0] for tree in checkouts] + [
            tree / paths[32 + index] for index, tree in enumerate(checkouts[1:])
        ]
        held = [stack.enter_context(path.open("r+b")) for path in held_paths]
        opening = [descriptor_snapshot(handle, path) for handle, path in zip(held, held_paths)]
        started = time.perf_counter()
        with patch.dict(os.environ, env, clear=True):
            for _ in range(64):
                slice_start = time.perf_counter()
                result = scan(repo, state_dir=base / "worker-state", **BUDGET)
                slices.append(dict(result, elapsed_seconds=time.perf_counter() - slice_start))
                if result["worktrees"] != len(checkouts):
                    raise AssertionError("background worker missed registered fixture checkouts")
                if result["status"] == "idle":
                    break
                if result["status"] not in {"limited", "complete"}:
                    raise RuntimeError(f"worker could not run: {result['status']}")
            else:
                raise RuntimeError("worker failed to drain")
        elapsed = time.perf_counter() - started
        after = unique_extent_bytes(measured)
        if not 0 < after < before:
            raise AssertionError("FIEMAP did not show additional extent sharing")
        final = [tracked_snapshot(tree, paths, env) for tree in checkouts]
        if baseline != final:
            raise AssertionError("tracked bytes or Git state changed during worker sharing")
        if private != [(tree / "private.txt").read_bytes() for tree in checkouts[1:]]:
            raise AssertionError("untracked private edits changed")
        if opening != [descriptor_snapshot(handle, path) for handle, path in zip(held, held_paths)]:
            raise AssertionError("a held descriptor changed bytes or identity")
        # An existing writable descriptor must still be private after sharing.
        held[1].seek(0)
        held[1].write(b"post-scan private edit")
        held[1].flush()
        if descriptor_snapshot(held[1], held_paths[1]) == opening[1]:
            raise AssertionError("post-scan write did not reach the intended descriptor")
        if any(descriptor_snapshot(held[i], held_paths[i]) != opening[i]
               for i in range(len(held)) if i != 1):
            raise AssertionError("post-scan write leaked into another checkout")

    return dict(
        platform=platform.system(),
        kernel=platform.release(),
        filesystem="btrfs",
        worker_sha256=hashlib.sha256((ROOT / "linux_worker.py").read_bytes()).hexdigest(),
        t3_version=version,
        git_version=subprocess.check_output([git_path, "--version"], env=env, text=True).strip(),
        mode="stock_t3_git_background_only",
        fixture=dict(
            files_per_worktree=FILES, bytes_per_file=FILE_BYTES,
            linked_worktrees=len(checkouts) - 1, trees_including_main=len(checkouts),
            committed_revisions=REVISIONS, changed_files_per_revision=FILES_PER_REVISION,
            changed_bytes_per_changed_file=8 * 1024, dirty_linked_worktrees=len(private),
            staged_files_per_linked_worktree=1, unstaged_files_per_linked_worktree=1,
            untracked_files_per_linked_worktree=1,
        ),
        measurement="FIEMAP union of tracked regular-file data extents across main and linked worktrees, excluding Git objects, filesystem metadata, symlinks, untracked files and worker state",
        logical_tracked_file_bytes=len(measured) * FILE_BYTES,
        unique_physical_extent_bytes_before=before,
        unique_physical_extent_bytes_after=after,
        physical_extent_reduction_ratio=before / after,
        t3_create_seconds=creation,
        worker_budget=BUDGET,
        worker_total_seconds=elapsed,
        worker_slices=slices,
        verification=dict(
            tracked_hashes_unchanged=True, git_status_branch_and_commit_unchanged=True,
            staged_index_hashes_unchanged=True,
            checkout_snapshots_sha256_before=hashlib.sha256(
                json.dumps(baseline, sort_keys=True).encode()
            ).hexdigest(),
            checkout_snapshots_sha256_after=hashlib.sha256(
                json.dumps(final, sort_keys=True).encode()
            ).hexdigest(),
            private_untracked_bytes_unchanged=True, held_open_descriptors=len(held),
            held_descriptor_bytes_and_inode_unchanged=True,
            post_scan_write_through_held_descriptor_remained_private=True,
        ),
        verified_checkouts=baseline,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--t3", required=True, type=Path)
    parser.add_argument("--node", default=shutil.which("node"), type=Path)
    parser.add_argument("--git", default=Path("/usr/bin/git"), type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve(), prefix="strata-t3-background-") as folder:
        result = trial(args, Path(folder))
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
