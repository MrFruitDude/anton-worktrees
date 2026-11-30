#!/usr/bin/env python3
"""Compare complete 12-worktree lifecycles and exact retained data extents."""
import argparse
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[3]
sys.path[:0] = [str(BENCH), str(BENCH / "results/t3-linux-5399/harness")]
from qualify import extent
from t3_large_linux import NODE_RPC, PersistentRpc, make_env, make_fixture, output, trace_hits
from thread_open import port, service, wait
from thread_open_holdout import manifest, sha

ORDERS = (("stock", "anton"), ("anton", "stock"))
WORKTREES = 12
FILES = 4
FILE_BYTES = 32 << 20
RELATIVE = "blob-00.bin"


def merge_spans(spans):
    end = 0
    total = 0
    for left, right in sorted(spans):
        if right > end:
            total += right - max(left, end)
            end = right
    return total


def data_union(groups, tracked):
    grouped = {}
    for label, trees in groups.items():
        spans = []
        for tree in trees:
            for relative in tracked:
                path = tree / relative
                assert path.is_file() and not path.is_symlink()
                covered = 0
                for logical, physical, length, flags in extent(path):
                    # Incompressible data must map directly to a nonzero extent.
                    # The only expected flags are LAST and SHARED.
                    assert flags & ~0x2001 == 0 and logical == covered and physical > 0 and length > 0
                    covered += length
                    spans.append((physical, physical + length))
                assert covered == FILE_BYTES
        grouped[label] = spans
    return {
        "tracked_asset_data_union_bytes": merge_spans(span for items in grouped.values() for span in items),
        "by_group_union_bytes": {label: merge_spans(items) for label, items in grouped.items()},
        "file_count": sum(len(trees) for trees in groups.values()) * len(tracked),
    }


def allocation(paths, exclude=()):
    seen = set()
    total = 0
    excluded = set(exclude)
    for root in paths:
        members = root.rglob("*") if root.is_dir() else (root,)
        for path in members:
            if path in excluded:
                continue
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            key = st.st_dev, st.st_ino
            if stat.S_ISREG(st.st_mode) and key not in seen:
                seen.add(key)
                total += st.st_blocks * 512
    return total


def sweep(installed, env):
    started = time.perf_counter_ns()
    result = subprocess.run([installed, "maintain"], check=True, text=True, capture_output=True, env=env)
    assert not result.stderr, result.stderr
    duration = (time.perf_counter_ns() - started) / 1e6
    report = [json.loads(line) for line in result.stdout.splitlines()]
    assert any("status" in row for row in report)
    return {"wall_ms": duration, "reports": report}



def git(env, path, *arguments):
    return output("/usr/bin/git", "-C", path, *arguments, env=env)


def run_arm(args, root, fixture, arm):
    root.mkdir()
    state = root / "state"
    env = make_env(root, "/usr/bin/git", state)
    repo = root / "fixture"
    output("/usr/bin/git", "clone", "-q", "-b", "main", fixture, repo, env=env)
    head = git(env, repo, "rev-parse", "HEAD")
    tree = git(env, repo, "rev-parse", "HEAD^{tree}")
    expected = manifest(repo)
    paths = [path for path in git(env, repo, "ls-files", "-z").split("\0") if path]
    assert len(paths) == FILES and all((repo / path).stat().st_size == FILE_BYTES for path in paths)
    assert not git(env, repo, "status", "--porcelain=v1")
    lifecycle_start = time.perf_counter_ns()
    installation_ms = None
    adapter = None
    if arm == "anton":
        fake = root / "installer-bin"
        fake.mkdir()
        ctl = fake / "systemctl"
        ctl.write_text("""#!/bin/sh
[ "$1" = --user ] || exit 88
shift
case "$1" in
  show) printf 'LoadState=not-found\nFragmentPath=\n' ;;
  daemon-reload|enable|start) exit 0 ;;
  *) exit 89 ;;
esac
""")
        ctl.chmod(0o700)
        start = time.perf_counter_ns()
        output(args.anton, "install", env={**env, "PATH": str(fake) + os.pathsep + "/usr/bin:/bin"})
        installation_ms = (time.perf_counter_ns() - start) / 1e6
        adapter = state / "bin/git"
        assert adapter.is_symlink() and sha(adapter) == sha(args.anton)
        assert output(adapter, "--version", env=env) == output("/usr/bin/git", "--version", env=env)
        env["PATH"] = str(adapter.parent) + os.pathsep + env["PATH"]
        assert shutil.which("git", path=env["PATH"]) == str(adapter)
    trace = Path(env["STRATA_TRACE"])
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    profile = Path(env["T3CODE_HOME"])
    argv = [args.t3, "--host", "127.0.0.1", "--port", str(listen),
            "--base-dir", profile, "--no-browser", "--auto-bootstrap-project-from-cwd",
            "--log-level", "error"]
    registration_ms = None
    preparation = None
    maintenance = []
    seed = None
    creates = []
    trees = []
    with service(argv, root / "server.log", repo, env) as proc:
        descriptor = wait(url + "/.well-known/t3/environment", proc)
        assert descriptor["serverVersion"] == "0.1.14-nightly.20261129.5452"
        assert descriptor["capabilities"].get("fastWorktreeCheckout") is not True
        token = output(args.t3, "auth", "session", "issue", "--base-dir", profile,
                       "--scope", "source-control:write", "--scope", "filesystem:read",
                       "--scope", "orchestration:read", "--ttl", "15m", "--token-only", env=env)
        rpc = PersistentRpc(Path("/usr/bin/node"), listen, token, env, args.rpc_js)
        try:
            settings, _, _ = rpc.request("server.getSettings", {})
            assert settings["fastWorktreeCheckout"] is False
            if adapter:
                installed = state / "current/strata-worktrees"
                start = time.perf_counter_ns()
                output(installed, "register", repo, env=env)
                registration_ms = (time.perf_counter_ns() - start) / 1e6
            ready_ms = (time.perf_counter_ns() - lifecycle_start) / 1e6
            for index in range(WORKTREES):
                branch = f"bench-{index}"
                before_hits = trace_hits(trace)
                operational_start = time.perf_counter_ns()
                res, elapsed, outer_ms = rpc.request("vcs.createWorktree", {
                    "cwd": str(repo), "refName": "main", "newRefName": branch, "path": None,
                })
                checkout = Path(res["worktree"]["path"]).resolve(strict=True)
                status_start = time.perf_counter_ns()
                status = git(env, checkout, "status", "--porcelain=v1", "--untracked-files=all")
                status_ms = (time.perf_counter_ns() - status_start) / 1e6
                operational_ms = (time.perf_counter_ns() - operational_start) / 1e6
                hit = trace_hits(trace) - before_hits
                assert hit == int(adapter is not None and index > 0)
                assert not status and checkout.is_relative_to(profile) and checkout not in trees
                trees.append(checkout)
                assert git(env, checkout, "branch", "--show-current") == branch
                assert git(env, checkout, "rev-parse", "HEAD") == head and manifest(checkout) == expected
                mapped = None
                if seed:
                    sample_seed, sample_checkout = extent(seed / RELATIVE), extent(checkout / RELATIVE)
                    mapped = ([(e[0], e[1], e[2]) for e in sample_seed] ==
                              [(e[0], e[1], e[2]) for e in sample_checkout])
                    assert mapped
                creates.append(dict(branch=branch, cold=index == 0, create_rpc_ms=elapsed,
                                    create_rpc_outer_ms=outer_ms, first_status_ms=status_ms,
                                    create_and_status_ms=operational_ms, seed_hits=hit,
                                    sample_shared_extent=mapped, clean_status=True, manifest=expected))
                if index == 0 and adapter:
                    assert not list(state.rglob("index.sha256"))
                    queued, = list(state.rglob("requested.json"))
                    assert queued.is_file()
                    preparation = sweep(installed, env)
                    assert not queued.exists()
                    assert any(row.get("requested_warm") is True for row in preparation["reports"])
                    seed, = [p.parent / "tree" for p in state.rglob("index.sha256")]
        finally:
            rpc.close()

    groups = {"source": [repo], "t3_worktrees": trees, "seed_payloads": [seed] if seed else []}
    before_edit = data_union(groups, paths)
    edited = trees[-1] / RELATIVE
    original = edited.read_bytes()
    times = edited.stat()
    changed = bytes([original[0] ^ 1]) + original[1:]
    edit_started = time.perf_counter_ns()
    with edited.open("r+b") as stream:
        stream.write(changed[:1])
    os.utime(edited, ns=(times.st_atime_ns, times.st_mtime_ns))
    check = edited.stat()
    assert check.st_mtime_ns == times.st_mtime_ns and check.st_size == times.st_size
    assert git(env, trees[-1], "status", "--porcelain=v1") == f"M {RELATIVE}"
    edit_ms = (time.perf_counter_ns() - edit_started) / 1e6
    assert edited.read_bytes() == changed
    for other in [repo, *trees[:-1]]:
        assert (other / RELATIVE).read_bytes() == original
        assert not git(env, other, "status", "--porcelain=v1")
    if adapter:
        for _ in range(64):
            record = sweep(installed, env)
            maintenance.append(record)
            if any(report.get("status") == "idle" for report in record["reports"]):
                break
        else:
            raise AssertionError("bounded maintenance did not reach idle")
    start_sync = time.perf_counter_ns()
    output("/usr/bin/sync", "-f", root, env=env)
    sync_ms = (time.perf_counter_ns() - start_sync) / 1e6
    final = data_union(groups, paths)
    assert not any((profile / "caches/worktree-checkouts").rglob("*"))
    assert len(list(state.rglob("index.sha256"))) == int(bool(seed))
    assert edited.read_bytes() == changed
    assert git(env, trees[-1], "status", "--porcelain=v1") == f"M {RELATIVE}"
    assert manifest(repo) == expected and not git(env, repo, "status", "--porcelain=v1")
    for index, other in enumerate(trees):
        assert git(env, other, "rev-parse", "HEAD") == head
        assert git(env, other, "branch", "--show-current") == f"bench-{index}"
        if other != trees[-1]:
            assert manifest(other) == expected and not git(env, other, "status", "--porcelain=v1")
    # Confirm every other file in the edited tree remains byte-identical.
    assert all((trees[-1] / path).read_bytes() == (repo / path).read_bytes()
               for path in paths if path != RELATIVE)
    checkout_total = sum(row["create_and_status_ms"] for row in creates)
    final_maintenance = sum(row["wall_ms"] for row in maintenance)
    lifecycle_ms = ready_ms + checkout_total + (preparation["wall_ms"] if preparation else 0) + edit_ms + final_maintenance + sync_ms
    return dict(arm=arm, head=head, tree=tree, files=FILES, worktree_count=WORKTREES,
                installed_adapter=adapter is not None, installation_ms=installation_ms,
                private_registration_ms=registration_ms, preparation=preparation,
                profiles_ready_ms=ready_ms, creates=creates, timed_create_and_status_total_ms=checkout_total,
                final_maintenance=maintenance, final_maintenance_total_ms=final_maintenance,
                edit_and_detection_ms=edit_ms, durability_sync_ms=sync_ms,
                lifecycle_operational_ms=lifecycle_ms,
                through_final_measurement_wall_ms=(time.perf_counter_ns() - lifecycle_start) / 1e6,
                before_edit_storage=before_edit, final_storage=final,
                git_object_allocated_bytes=allocation([repo / ".git/objects"]),
                git_other_metadata_allocated_bytes=allocation([repo / ".git", *(t / ".git" for t in trees)],
                    [p for p in (repo / ".git/objects").rglob("*") if p.is_file()]),
                anton_state_nonpayload_allocated_bytes=allocation([state] if state.exists() else [],
                    [seed / p for p in paths] if seed else []),
                t3_metadata_allocated_bytes=allocation([profile],
                    [t / p for t in trees for p in (*paths, ".git")]),
                restored_mtime_edit_detected=True, original_peers_integrity_verified=WORKTREES,
                untouched_checkout_manifest=expected, edited_checkout_manifest=manifest(trees[-1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "anton", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name in ("t3", "anton", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    assert output("findmnt", "-n", "-o", "FSTYPE", "-T", args.scratch) == "btrfs"
    assert shutil.disk_usage(args.scratch).free > 4 * (1 << 30)
    assert output("findmnt", "-n", "-o", "SOURCE", "-T", args.scratch)
    report = dict(status="RUNNING", filesystem="btrfs", kernel=os.uname().release,
                  git=output("/usr/bin/git", "--version"), t3=output(args.t3, "--version"),
                  t3_sha256=sha(args.t3), anton=output(args.anton, "--version"),
                  anton_sha256=sha(args.anton), orders=ORDERS, pairs=[])
    assert report["anton"] == "strata-worktrees 0.2.0-rc.6"
    assert report["anton_sha256"] == "cd2c3ee219e62842382d08bf2a6a10b2267d7ae69ed32c8794a9e1e7dca09d07"
    assert report["t3_sha256"] == "bdbc8b5e0ef10a146f212994e1c4c8ab83de31295be35af0981eba886f889533"

    def checkpoint():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(report, indent=2) + "\n")
        temp.replace(args.output)

    checkpoint()
    with tempfile.TemporaryDirectory(prefix="anton-amortized-", dir=args.scratch) as folder:
        base = Path(folder)
        args.rpc_js = base / "persistent.mjs"
        args.rpc_js.write_text(NODE_RPC)
        home = base / "fixture-home"
        home.mkdir()
        env = dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                   GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
                   GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
        fixture = base / "assets"
        report["fixture"] = make_fixture(fixture, FILES, FILE_BYTES, env)
        for pair, order in enumerate(ORDERS, 1):
            for position, arm in enumerate(order, 1):
                print(pair, arm, flush=True)
                with tempfile.TemporaryDirectory(prefix="profile-", dir=base) as profile:
                    load = os.getloadavg()
                    root = Path(profile) / "arm"
                    try:
                        row = run_arm(args, root, fixture, arm)
                        row.update(pair=pair, position=position, load_before=load, load_after=os.getloadavg())
                        report["pairs"].append(row)
                        checkpoint()
                    finally:
                        if (root / "state/seeds").is_dir():
                            output(args.anton, "clear-seeds", env={
                                "HOME": str(root / "home"), "STRATA_HOME": str(root / "state"),
                                "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
                            })
    report["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
