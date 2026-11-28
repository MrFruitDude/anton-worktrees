#!/usr/bin/env python3
"""Bounded real-source Linux Btrfs worktree sharing qualification.

Uses only public T3 source at a pinned commit. The fixture is sparse because
the complete 440 MB tree multiplied by 13 checkouts exceeds the 4 GiB cap.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

URL = "https://github.com/pingdotgg/t3code.git"
REVISION = "c48413adf9ccba9aace252012155bdc8e99b9e5a"
SPARSE = ("packages", "apps/web/src", "apps/server/src", "apps/desktop/src")
MAX_BYTES = 4 * 1024**3
FIEMAP = 0xC020660B
FIEMAP_HEADER = struct.Struct("=QQIIII")
FIEMAP_EXTENT = struct.Struct("=QQQQQIIII")


def run(argv, *, env, timeout=300):
    """Run at low scheduler and idle I/O priority."""
    cmd = ["nice", "-n", "15", "ionice", "-c", "3", *map(str, argv)]
    result = subprocess.run(cmd, env=env, text=True, capture_output=True,
                            timeout=timeout, check=False)
    if result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {cmd!r}\n"
            f"stdout={result.stdout[-4000:]}\nstderr={result.stderr[-4000:]}")
    return result


def timed(argv, *, env, timeout=300):
    host_before = host_load()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter()
    result = run(argv, env=env, timeout=timeout)
    wall = time.perf_counter() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    host_after = host_load()
    return result, {
        "wall_seconds": wall,
        "child_user_cpu_seconds": after.ru_utime - before.ru_utime,
        "child_system_cpu_seconds": after.ru_stime - before.ru_stime,
        "child_block_input_ops": after.ru_inblock - before.ru_inblock,
        "child_block_output_ops": after.ru_oublock - before.ru_oublock,
        "host_load_before": host_before,
        "host_load_after": host_after,
    }


def host_load():
    result = {"load_average_1_5_15": list(os.getloadavg())}
    for resource_name in ("cpu", "io"):
        path = Path("/proc/pressure") / resource_name
        if path.exists():
            result[f"psi_{resource_name}"] = path.read_text().strip()
    return result


def normalize_public(value, base: Path, binary: Path, scratch: Path):
    """Remove machine-local paths from publishable raw evidence."""
    if isinstance(value, dict):
        return {key: normalize_public(item, base, binary, scratch)
                for key, item in value.items()}
    if isinstance(value, list):
        return [normalize_public(item, base, binary, scratch) for item in value]
    if isinstance(value, str):
        for path, label in sorted(((str(base), "$FIXTURE"),
                                   (str(binary.resolve()), "$BINARY"),
                                   (str(scratch), "$SCRATCH"),
                                   (str(Path.home()), "$HOME")),
                                  key=lambda item: len(item[0]), reverse=True):
            value = value.replace(path, label)
    return value


def git(repo, *args, env, timeout=300):
    return run(["/usr/bin/git", "-C", repo, *args], env=env, timeout=timeout).stdout


def low_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path, followlinks=False):
        for name in files:
            item = Path(root, name)
            try:
                if not item.is_symlink():
                    total += item.stat().st_blocks * 512
            except FileNotFoundError:
                continue
    return total


def ensure_cap(path: Path) -> int:
    amount = low_bytes(path)
    if amount > MAX_BYTES:
        raise RuntimeError(f"fixture exceeds 4 GiB cap: {amount} allocated bytes")
    return amount


def merge(intervals):
    end = total = 0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total


def file_extents(path: Path, counters: dict[str, int]):
    """Return physical data extents and count any untrustworthy extent types."""
    intervals = []
    start = 0
    count = 64
    with path.open("rb", buffering=0) as f:
        while True:
            data = bytearray(FIEMAP_HEADER.size + count * FIEMAP_EXTENT.size)
            FIEMAP_HEADER.pack_into(data, 0, start, (1 << 64) - 1 - start,
                                    1, 0, count, 0)
            fcntl.ioctl(f.fileno(), FIEMAP, data, True)
            mapped = FIEMAP_HEADER.unpack_from(data)[3]
            if not mapped:
                break
            for i in range(mapped):
                logical, physical, length, _, _, flags, *_ = FIEMAP_EXTENT.unpack_from(
                    data, FIEMAP_HEADER.size + i * FIEMAP_EXTENT.size)
                if flags & 0x200:  # inline bytes live in filesystem metadata
                    counters["inline_extents_skipped"] += 1
                elif flags & (0x8 | 0x2 | 0x4):
                    # Encoded/compressed, unknown, or delalloc extents.
                    counters["unsupported_extents_skipped"] += 1
                elif length:
                    intervals.append((physical, physical + length))
                start = logical + length
                if flags & 1:  # FIEMAP_EXTENT_LAST
                    return intervals
    return intervals


def tree_allocation(root: Path, counters: dict[str, int]) -> int:
    intervals = []
    for directory, _, names in os.walk(root, followlinks=False):
        for name in names:
            path = Path(directory, name)
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                intervals.extend(file_extents(path, counters))
            except FileNotFoundError:
                continue
    return merge(intervals)


def worktree_path(base: Path, index: int) -> Path:
    return base / f"wt-{index:02d}"


def manifest(repo: Path, env, *, verify_contents=False) -> dict:
    """Describe the index and optionally verify files and symlinks against Git blobs."""
    entries = {}
    totals = {"regular_files": 0, "logical_bytes": 0, "symlinks": 0,
              "symlink_target_bytes": 0, "executable_files": 0, "gitlinks": 0,
              "sparse_paths_absent": 0, "content_mismatches": 0}
    object_format = git(repo, "rev-parse", "--show-object-format", env=env).strip()
    algorithm = "sha256" if object_format == "sha256" else "sha1"
    rows = git(repo, "ls-files", "--stage", "-z", env=env).split("\0")
    for row in rows:
        if not row:
            continue
        metadata, name = row.split("\t", 1)
        mode_text, oid, stage_text = metadata.split()
        if stage_text != "0":
            raise RuntimeError(f"unmerged index entry in worktree: {name}")
        path = repo / name
        try:
            st = path.lstat()
        except FileNotFoundError:
            totals["sparse_paths_absent"] += 1
            continue
        mode = stat.S_IMODE(st.st_mode)
        if mode_text == "120000" and stat.S_ISLNK(st.st_mode):
            target = os.fsencode(os.readlink(path))
            blob = hashlib.new(algorithm)
            blob.update(f"blob {len(target)}\0".encode())
            blob.update(target)
            observed = blob.hexdigest()
            entries[name] = {"kind": "symlink", "mode": mode, "git_mode": mode_text,
                             "index_oid": oid, "git_oid_observed": observed,
                             "sha256": hashlib.sha256(target).hexdigest(),
                             "target_bytes": len(target)}
            totals["symlinks"] += 1
            totals["symlink_target_bytes"] += len(target)
            totals["content_mismatches"] += observed != oid
        elif mode_text in {"100644", "100755"} and stat.S_ISREG(st.st_mode):
            observed = content_sha256 = None
            if verify_contents:
                blob = hashlib.new(algorithm)
                blob.update(f"blob {st.st_size}\0".encode())
                h = hashlib.sha256()
                with path.open("rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        blob.update(block)
                        h.update(block)
                observed = blob.hexdigest()
                content_sha256 = h.hexdigest()
                totals["content_mismatches"] += observed != oid
            entries[name] = {"kind": "file", "mode": mode, "git_mode": mode_text,
                             "bytes": st.st_size, "index_oid": oid,
                             "git_oid_observed": observed, "sha256": content_sha256}
            totals["regular_files"] += 1
            totals["logical_bytes"] += st.st_size
            totals["executable_files"] += bool(mode & 0o111)
        elif stat.S_ISDIR(st.st_mode):
            if mode_text == "160000":
                totals["gitlinks"] += 1
    index_entries = {
        name: {key: value for key, value in entry.items()
               if key in {"kind", "mode", "git_mode", "bytes", "target_bytes", "index_oid"}}
        for name, entry in entries.items()
    }
    canonical = json.dumps(index_entries, sort_keys=True, separators=(",", ":")).encode()
    return {"index_manifest_sha256": hashlib.sha256(canonical).hexdigest(),
            "object_format": object_format, **totals, "entries": entries}


def sparse_config(repo: Path, env):
    git(repo, "sparse-checkout", "init", "--cone", env=env)
    git(repo, "sparse-checkout", "set", "--cone", *SPARSE, env=env)


def selected_tree_size() -> tuple[int, int, dict]:
    # GitHub's pinned tree API reports blob sizes from tree metadata. Unlike
    # git ls-tree -l in a partial clone, it does not lazy-fetch blob contents.
    url = f"https://api.github.com/repos/pingdotgg/t3code/git/trees/{REVISION}?recursive=1"
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "strata-worktree-corpus-benchmark"})
    with urllib.request.urlopen(request, timeout=45) as response:
        body = response.read()
    tree = json.loads(body)
    if tree.get("truncated"):
        raise RuntimeError("GitHub API returned a truncated pinned tree")
    full = selected = 0
    for entry in tree.get("tree", []):
        if entry.get("type") != "blob" or "size" not in entry:
            continue
        path, size = entry["path"], entry["size"]
        full += size
        if any(path == part or path.startswith(part + "/") for part in SPARSE):
            selected += size
    return full, selected, {"url": url, "tree_sha": tree.get("sha"),
                            "truncated": False, "response_sha256": hashlib.sha256(body).hexdigest()}


def revision_sample(repo: Path, env, n=12) -> list[str]:
    commits = git(repo, "rev-list", "--first-parent", "--max-count=111", REVISION,
                  env=env).splitlines()
    if len(commits) < n:
        raise RuntimeError(f"pinned history has only {len(commits)} first-parent commits")
    return [commits[i * 10] for i in range(n)]


def prepare(base: Path, env) -> tuple[Path, list[str], dict]:
    repo = base / "source"
    clone, timing = timed(["/usr/bin/git", "clone", "--filter=blob:none", "--no-tags",
                           "--no-checkout", URL, repo], env=env, timeout=600)
    # Fetch the immutable pinned commit even if the branch advanced after the
    # public source snapshot was selected. Set a disposable local branch while
    # leaving the worktree and index unmaterialized.
    git(repo, "fetch", "--no-tags", "origin", REVISION, env=env, timeout=600)
    rev = git(repo, "rev-parse", REVISION, env=env).strip()
    if rev != REVISION:
        raise RuntimeError(f"pinned revision mismatch: {rev}")
    if git(repo, "rev-parse", "--is-shallow-repository", env=env).strip() != "false":
        raise RuntimeError("clone unexpectedly shallow")
    git(repo, "update-ref", "refs/heads/strata-corpus-pinned", REVISION, env=env)
    git(repo, "symbolic-ref", "HEAD", "refs/heads/strata-corpus-pinned", env=env)
    git(repo, "config", "extensions.worktreeConfig", "true", env=env)
    sparse_config(repo, env)
    git(repo, "checkout", "--detach", REVISION, env=env)
    revisions = revision_sample(repo, env)
    add_timings = []
    for index, commit in enumerate(revisions):
        target = worktree_path(base, index)
        start = time.perf_counter()
        cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        host_before = host_load()
        git(repo, "worktree", "add", "--detach", "--no-checkout",
            target, commit, env=env)
        sparse_config(target, env)
        git(target, "checkout", "--detach", commit, env=env)
        cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        add_timings.append({
            "index": index,
            "revision": commit,
            "wall_seconds": time.perf_counter() - start,
            "child_user_cpu_seconds": cpu_after.ru_utime - cpu_before.ru_utime,
            "child_system_cpu_seconds": cpu_after.ru_stime - cpu_before.ru_stime,
            "child_block_input_ops": cpu_after.ru_inblock - cpu_before.ru_inblock,
            "child_block_output_ops": cpu_after.ru_oublock - cpu_before.ru_oublock,
            "host_load_before": host_before,
            "host_load_after": host_load(),
        })
        if git(target, "status", "--porcelain", env=env).strip():
            raise RuntimeError(f"new checkout is dirty: {target}")
    listing = git(repo, "worktree", "list", "--porcelain", env=env)
    paths = [line.removeprefix("worktree ") for line in listing.splitlines()
             if line.startswith("worktree ")]
    if len(paths) != 13:
        raise RuntimeError(f"expected base + 12 linked worktrees, saw {len(paths)}")
    full_bytes, selected_bytes, tree_api = selected_tree_size()
    return repo, revisions, {
        "clone_command": "git clone --filter=blob:none --no-tags --no-checkout",
        "shallow": False,
        "clone_timing": timing,
        "native_git_worktree_add_timings": add_timings,
        "native_git_worktree_add_wall_seconds_total": sum(x["wall_seconds"] for x in add_timings),
        "native_git_worktree_add_user_cpu_seconds_total": sum(
            x["child_user_cpu_seconds"] for x in add_timings),
        "native_git_worktree_add_system_cpu_seconds_total": sum(
            x["child_system_cpu_seconds"] for x in add_timings),
        "worktree_count_divergent": len(revisions),
        "checkout_count_including_base": len(paths),
        "sampled_commits": revisions,
        "fixed_revision": REVISION,
        "full_tree_logical_bytes_at_fixed_revision": full_bytes,
        "sparse_profile": list(SPARSE),
        "sparse_profile_logical_bytes_at_fixed_revision": selected_bytes,
        "tree_metadata_source": tree_api,
        "git_clone_stderr": clone.stderr[-1000:],
    }


def maintain(binary: Path, base: Path, state: Path, env, checkpoint,
             max_passes=256, max_seconds=1200):
    env = {**env, "STRATA_HOME": str(state)}
    state.mkdir(mode=0o700)
    _, watch_timing = timed([binary, "watch", base], env=env)
    phase_rows = [{"phase": "watch", **watch_timing}]
    reports = []
    start = time.perf_counter()
    complete = False
    stop_reason = "pass_budget"
    for index in range(max_passes):
        if time.perf_counter() - start >= max_seconds:
            stop_reason = "wall_budget"
            break
        result, timing = timed([binary, "maintain"], env=env, timeout=180)
        phase_rows.append({"phase": "maintain", "pass": index + 1, **timing})
        pass_reports = []
        for line in result.stdout.splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and "files_checked" in value:
                pass_reports.append(value)
        reports.append({"pass": index + 1, "stdout": result.stdout.strip(),
                        "stderr": result.stderr.strip(), "reports": pass_reports})
        checkpoint(phase_rows, reports, False, "in_progress")
        if not pass_reports:
            status = json.loads(run([binary, "status"], env=env).stdout)
            if not status.get("registered") and index >= 2:
                stop_reason = "discovery_failed"
                break
            continue
        if all(not bool(report.get("limited")) for report in pass_reports):
            complete = True
            stop_reason = "queue_complete"
            break
    checkpoint(phase_rows, reports, complete, stop_reason)
    return phase_rows, reports, complete, stop_reason


def tracked_paths(repo: Path, env):
    for name in git(repo, "ls-files", "-z", env=env).split("\0"):
        if name:
            path = repo / name
            try:
                if path.is_symlink() or path.is_file():
                    yield path
            except FileNotFoundError:
                pass


def tracked_extent_allocation(repo: Path, env) -> tuple[int, dict]:
    intervals, counters = [], {"inline_extents_skipped": 0,
                               "unsupported_extents_skipped": 0}
    logical = regular = symlinks = 0
    trees = [repo, *[worktree_path(repo.parent, i) for i in range(12)]]
    for tree in trees:
        for path in tracked_paths(tree, env):
            if path.is_symlink():
                symlinks += 1
            else:
                regular += 1
                logical += path.stat().st_size
                intervals.extend(file_extents(path, counters))
    return merge(intervals), {**counters, "materialized_regular_files": regular,
                              "materialized_symlinks": symlinks,
                              "tracked_logical_bytes_in_all_checkouts": logical}


def verify_edit_isolation(repo: Path, env, base: Path, manifests: list[dict]) -> dict:
    """Break one shared extent, prove source and peer stay unchanged, restore it."""
    keys = set(manifests[0]["entries"])
    for row in manifests[1:3]:
        keys.intersection_update(row["entries"])
    relative = next((Path(name) for name in sorted(keys)
                     if all(row["entries"][name]["kind"] == "file"
                            and row["entries"][name]["bytes"] > 0
                            and row["entries"][name]["index_oid"] == manifests[0]["entries"][name]["index_oid"]
                            for row in manifests[:3])), None)
    if relative is None:
        raise RuntimeError("no same-content tracked file across source and first two revisions")
    source = repo / relative
    edited = worktree_path(base, 0) / relative
    peer = worktree_path(base, 1) / relative
    source_original = source.read_bytes()
    edited_original = edited.read_bytes()
    original_hash = hashlib.sha256(source_original).hexdigest()
    edited_hash_before = hashlib.sha256(edited_original).hexdigest()
    peer_hash_before = hashlib.sha256(peer.read_bytes()).hexdigest()
    with edited.open("ab") as f:
        f.write(b"\nstrata-btrfs-edit-isolation-probe\n")
        f.flush()
        os.fsync(f.fileno())
    edited_hash = hashlib.sha256(edited.read_bytes()).hexdigest()
    source_unchanged = hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    peer_unchanged = hashlib.sha256(peer.read_bytes()).hexdigest() == peer_hash_before
    edited.write_bytes(edited_original)
    restored = hashlib.sha256(edited.read_bytes()).hexdigest() == original_hash
    status = git(worktree_path(base, 0), "status", "--porcelain", env=env).strip()
    if status:
        raise RuntimeError(f"edit isolation restore left worktree dirty: {status[:300]}")
    return {"relative_path": str(relative),
            "source_unchanged_during_edit": source_unchanged,
            "peer_unchanged_during_edit": peer_unchanged,
            "target_changed_during_edit": edited_hash != edited_hash_before,
            "restored_hash_matches_original": restored}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True,
                        help="parent directory on Btrfs for one disposable fixture")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--worker-label", default="unspecified",
                        help="build/source identity label stored with the binary hash")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    scratch = args.scratch.resolve(strict=True)
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    fs = subprocess.run(["findmnt", "-n", "-o", "FSTYPE", "-T", str(scratch)],
                        text=True, capture_output=True, check=True).stdout.strip()
    if fs != "btrfs":
        parser.error(f"--scratch must be on Btrfs, got {fs!r}")
    env = {**os.environ, "HOME": str(scratch), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
           "GIT_LFS_SKIP_SMUDGE": "1", "LC_ALL": "C",
           "GIT_AUTHOR_NAME": "Strata corpus fixture",
           "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
           "GIT_COMMITTER_NAME": "Strata corpus fixture",
           "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
    base = Path(tempfile.mkdtemp(prefix="strata-t3-source-", dir=scratch)).resolve()
    result = {
        "schema": "strata.t3-source-corpus.v1",
        "source": {"url": URL, "revision": REVISION,
                   "revision_source": "pinned public GitHub commit",
                   "profile_scope_note": "Sparse source profile, not a full-project checkout. "
                   "Excludes vendored .repos, binary assets, and mobile vendored frameworks."},
        "host": {"platform": platform.platform(), "filesystem": fs,
                 "kernel": platform.release(),
                 "git": subprocess.run(["/usr/bin/git", "--version"], text=True,
                                       capture_output=True, check=True).stdout.strip(),
                 "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                 "binary_path": str(binary),
                 "worker_label": args.worker_label,
                 "compression_disabled_before_population": True,
        "counter_scope": "FIEMAP unique physical data extents; inline and filesystem metadata excluded",
        "fixture_cap_method": "sum of per-file st_blocks; conservative because shared extents are counted once per inode",
                 "max_fixture_allocated_bytes": MAX_BYTES},
        "phases": [], "maintenance_passes": [], "allocation": {},
        "integrity": {"worktrees_before": [], "worktrees_after": []},
        "limitations": ["Sparse source profile, not complete T3 checkout.",
                        "FIEMAP excludes inline bytes and filesystem metadata; whole-fixture count includes Git objects and Strata state.",
                        "Host-wide device I/O is not attributed to this fixture."],
    }
    try:
        run(["chattr", "+m", base], env=env)
        repo, _, prep = prepare(base, env)
        result["source"].update(prep)
        ensure_cap(base)
        trees = [repo, *[worktree_path(base, i) for i in range(12)]]
        before = []
        for tree in trees:
            state = git(tree, "status", "--porcelain", env=env).strip()
            if state:
                raise RuntimeError(f"baseline worktree dirty: {tree}: {state[:300]}")
            before.append(manifest(tree, env))
        result["integrity"]["worktrees_before"] = [
            {k: v for k, v in row.items() if k != "entries"} for row in before]
        result["integrity"]["all_baseline_worktrees_clean"] = True
        result["phases"].append({"phase": "native_git_clone", **prep["clone_timing"]})
        result["phases"].append({
            "phase": "native_git_worktree_add",
            "wall_seconds": prep["native_git_worktree_add_wall_seconds_total"],
            "child_user_cpu_seconds": prep["native_git_worktree_add_user_cpu_seconds_total"],
            "child_system_cpu_seconds": prep["native_git_worktree_add_system_cpu_seconds_total"]})
        counters = {"inline_extents_skipped": 0, "unsupported_extents_skipped": 0}
        tracked_before, detail_before = tracked_extent_allocation(repo, env)
        whole_before = tree_allocation(base, counters)
        result["allocation"]["before"] = {
            "tracked_payload_unique_physical_bytes": tracked_before,
            "tracked_detail": detail_before,
            "whole_fixture_unique_physical_bytes": whole_before,
            "whole_detail": counters,
            "per_inode_st_blocks_sum_bytes_cap_estimate": ensure_cap(base)}

        state_dir = base / "state"
        result["setup_phases"] = list(result["phases"])
        def checkpoint(phases, reports, complete, reason):
            result["phases"] = [*result["setup_phases"], *phases]
            result["maintenance_passes"] = reports
            result["maintenance"] = {
                "complete": complete,
                "stop_reason": reason,
                "passes": len(reports),
                "max_passes": 256,
                "max_wall_seconds": 1200,
                "cumulative_files_checked": sum(
                    int(row.get("files_checked", 0))
                    for item in reports for row in item.get("reports", [])),
                "cumulative_bytes_accepted": sum(
                    int(row.get("bytes_accepted", 0))
                    for item in reports for row in item.get("reports", [])),
                "cumulative_reindexed_worktrees": sum(
                    int(row.get("reindexed_worktrees", 0))
                    for item in reports for row in item.get("reports", [])),
                "cumulative_wall_seconds": sum(
                    phase.get("wall_seconds", 0) for phase in phases
                    if phase.get("phase") == "maintain")}
            output.write_text(json.dumps(
                normalize_public(result, base, binary, scratch),
                indent=2, sort_keys=True) + "\n")
        maint_phases, reports, complete, reason = maintain(
            binary, base, state_dir, env, checkpoint)
        result["phases"] = [*result["setup_phases"], *maint_phases]
        result.pop("setup_phases", None)
        result["maintenance_passes"] = reports
        result["maintenance"].update({"complete": complete, "stop_reason": reason,
                                      "passes": len(reports), "max_passes": 256,
                                      "max_wall_seconds": 1200})
        ensure_cap(base)
        after = []
        for tree in trees:
            state = git(tree, "status", "--porcelain", env=env).strip()
            if state:
                raise RuntimeError(f"worktree dirty after maintenance: {tree}: {state[:300]}")
            after.append(manifest(tree, env, verify_contents=True))
        result["integrity"]["worktrees_after"] = [
            {k: v for k, v in row.items() if k != "entries"} for row in after]
        result["integrity"]["tracked_content_hashes"] = [
            {name: {key: value for key, value in entry.items()
                    if key in {"git_mode", "index_oid", "git_oid_observed", "sha256"}}
             for name, entry in row["entries"].items()}
            for row in after]
        intact = all(a["index_manifest_sha256"] == b["index_manifest_sha256"]
                     and b["content_mismatches"] == 0 for a, b in zip(before, after))
        result["integrity"]["all_worktree_hashes_modes_and_symlinks_unchanged"] = intact
        if not intact:
            raise RuntimeError("tracked bytes, modes, symlink targets or paths changed")
        counters = {"inline_extents_skipped": 0, "unsupported_extents_skipped": 0}
        tracked_after, detail_after = tracked_extent_allocation(repo, env)
        whole_after = tree_allocation(base, counters)
        result["allocation"]["after"] = {
            "tracked_payload_unique_physical_bytes": tracked_after,
            "tracked_detail": detail_after,
            "whole_fixture_unique_physical_bytes": whole_after,
            "whole_detail": counters,
            "per_inode_st_blocks_sum_bytes_cap_estimate": ensure_cap(base)}
        result["allocation"]["tracked_payload_reduction_ratio"] = (
            tracked_before / tracked_after if tracked_after else None)
        result["allocation"]["tracked_payload_bytes_shared"] = tracked_before - tracked_after
        result["integrity"]["independent_edit_probe"] = verify_edit_isolation(
            repo, env, base, after)
        result["allocation"]["per_inode_st_blocks_sum_bytes_after_edit_probe"] = ensure_cap(base)
        result["complete"] = True
    except Exception as exc:
        result["complete"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["host"]["fixture_st_blocks_sum_bytes_on_error"] = low_bytes(base)
    finally:
        result["fixture_path"] = str(base) if args.keep else None
        output.write_text(json.dumps(
            normalize_public(result, base, binary, scratch),
            indent=2, sort_keys=True) + "\n")
        if not args.keep:
            shutil.rmtree(base, ignore_errors=True)
    print(json.dumps({"complete": result.get("complete"), "result": str(output),
                      "error": result.get("error"),
                      "tracked_payload_reduction_ratio": result.get("allocation", {}).get(
                          "tracked_payload_reduction_ratio")}, sort_keys=True))
    return 0 if result.get("complete") else 1


if __name__ == "__main__":
    sys.exit(main())
