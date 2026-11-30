#!/usr/bin/env python3
"""Compare installed Anton and stock foreground checkout on Linux T3 .5452."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[2]
sys.path[:0] = [str(BENCH), str(BENCH / "results/t3-linux-5399/harness")]
from qualify import extent
from t3_large_linux import NODE_RPC, PersistentRpc, make_env, make_fixture, output, trace_hits
from thread_open import port, service, wait
from thread_open_holdout import manifest, sha

ORDERS = (("stock", "anton"), ("anton", "stock"))
PRESET = {
    "source": (6001, 114354961, "apps/server/src/assets/AssetAccess.test.ts"),
    "assets": (4, 4 * (32 << 20), "blob-00.bin"),
}


def git(env, path, *arguments):
    return output("/usr/bin/git", "-C", path, *arguments, env=env)


def run_arm(args, root, fixtures, corpus, arm):
    root.mkdir()
    state = root / "state"
    env = make_env(root, "/usr/bin/git", state)
    repo = root / "fixture"
    output("/usr/bin/git", "clone", "-q", "-b", "main", fixtures[corpus], repo, env=env)
    head = git(env, repo, "rev-parse", "HEAD")
    tree = git(env, repo, "rev-parse", "HEAD^{tree}")
    expected = manifest(repo)
    files, total_bytes, relative = PRESET[corpus]
    paths = [path for path in git(env, repo, "ls-files", "-z").split("\0") if path]
    assert len(paths) == files and sum((repo / path).stat().st_size for path in paths) == total_bytes
    if corpus == "source":
        assert tree == "b9fd7825cf27b09c946322d8f54d52884813154b"
        assert expected == "07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863"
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
    warm_ms = None
    receipt = None
    seed = None
    creates = []
    trees = []
    with service(argv, root / "server.log", repo, env) as proc:
        descriptor = wait(url + "/.well-known/t3/environment", proc, attempts=getattr(args, "startup_attempts", 200))
        assert descriptor["serverVersion"] == getattr(args, "server_version", "0.1.14-nightly.20261129.5452")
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
            for index in range(4):
                branch = f"bench-{index}"
                before_hits = trace_hits(trace)
                res, elapsed, outer_ms = rpc.request("vcs.createWorktree", {
                    "cwd": str(repo), "refName": "main", "newRefName": branch, "path": None,
                })
                checkout = Path(res["worktree"]["path"]).resolve(strict=True)
                status_start = time.perf_counter_ns()
                status = git(env, checkout, "status", "--porcelain=v1", "--untracked-files=all")
                status_ms = (time.perf_counter_ns() - status_start) / 1e6
                hit = trace_hits(trace) - before_hits
                assert hit == int(adapter is not None and index > 0)
                assert not status and checkout.is_relative_to(profile) and checkout not in trees
                trees.append(checkout)
                assert git(env, checkout, "branch", "--show-current") == branch
                assert git(env, checkout, "rev-parse", "HEAD") == head and manifest(checkout) == expected
                mapped = None
                if seed:
                    sample_seed, sample_checkout = extent(seed / relative), extent(checkout / relative)
                    mapped = ([(e[0], e[1], e[2]) for e in sample_seed] ==
                              [(e[0], e[1], e[2]) for e in sample_checkout])
                    assert mapped
                creates.append(dict(branch=branch, cold=index == 0, create_rpc_ms=elapsed,
                                    create_rpc_outer_ms=outer_ms, first_status_ms=status_ms,
                                    create_and_status_ms=elapsed + status_ms, seed_hits=hit,
                                    sample_shared_extent=mapped, clean_status=True, manifest=expected))
                if index == 0 and adapter:
                    start = time.perf_counter_ns()
                    receipt = [json.loads(line) for line in
                               output(installed, "warm", env=env).splitlines()]
                    warm_ms = (time.perf_counter_ns() - start) / 1e6
                    assert any(row.get("warm") is True for row in receipt)
                    seed, = [p.parent / "tree" for p in state.rglob("index.sha256")]
        finally:
            rpc.close()

    edited = trees[-1] / relative
    original = edited.read_bytes()
    times = edited.stat()
    changed = bytes([original[0] ^ 1]) + original[1:]
    with edited.open("r+b") as stream:
        stream.write(changed[:1])
    os.utime(edited, ns=(times.st_atime_ns, times.st_mtime_ns))
    check = edited.stat()
    assert check.st_mtime_ns == times.st_mtime_ns and check.st_size == times.st_size
    assert git(env, trees[-1], "status", "--porcelain=v1") == f"M {relative}"
    assert edited.read_bytes() == changed
    for other in [repo, *trees[:-1]]:
        assert (other / relative).read_bytes() == original
        assert not git(env, other, "status", "--porcelain=v1")
    git(env, trees[-1], "restore", "--", relative)
    assert manifest(trees[-1]) == expected and not git(env, trees[-1], "status", "--porcelain=v1")
    assert not any((profile / "caches/worktree-checkouts").rglob("*"))
    return dict(corpus=corpus, arm=arm, head=head, tree=tree, files=files, fixture_bytes=total_bytes,
                installed_adapter=adapter is not None, installation_ms=installation_ms,
                private_registration_ms=registration_ms, seed_preparation_ms=warm_ms, warm_receipt=receipt, creates=creates,
                restored_mtime_edit_detected=True, original_peers_integrity_verified=4,
                restored_manifest=expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "anton", "bundle", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    for name in ("t3", "anton", "bundle", "scratch"):
        setattr(args, name, getattr(args, name).resolve(strict=True))
    assert output("findmnt", "-n", "-o", "FSTYPE", "-T", args.scratch) == "btrfs"
    assert sha(args.bundle) == "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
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

    if args.resume:
        old = json.loads(args.output.read_text())
        assert old["status"] == "RUNNING" and old["anton_sha256"] == report["anton_sha256"]
        assert old["t3_sha256"] == report["t3_sha256"]
        report["pairs"] = old["pairs"]
        report["resumed_after_completed_profiles"] = len(old["pairs"])
    checkpoint()
    with tempfile.TemporaryDirectory(prefix="anton-checkout-", dir=args.scratch) as folder:
        base = Path(folder)
        args.rpc_js = base / "persistent.mjs"
        args.rpc_js.write_text(NODE_RPC)
        home = base / "fixture-home"
        home.mkdir()
        env = dict(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8",
                   GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
                   GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
        fixtures = {name: base / name for name in ("source", "assets")}
        output("/usr/bin/git", "clone", "-q", "-b", "main", args.bundle, fixtures["source"], env=env)
        make_fixture(fixtures["assets"], 4, 32 << 20, env)
        for corpus, orders in (("source", ORDERS), ("assets", ORDERS[::-1])):
            for pair, order in enumerate(orders, 1):
                for position, arm in enumerate(order, 1):
                    if any(row["corpus"] == corpus and row["pair"] == pair and row["arm"] == arm
                           for row in report["pairs"]):
                        continue
                    print(corpus, pair, arm, flush=True)
                    with tempfile.TemporaryDirectory(prefix="profile-", dir=base) as profile:
                        load = os.getloadavg()
                        root = Path(profile) / "arm"
                        try:
                            row = run_arm(args, root, fixtures, corpus, arm)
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
