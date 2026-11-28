#!/usr/bin/env python3
"""Measure remounted APFS occupancy for 40 prepared-cache packaged T3 repeats."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import resource
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "checkout-macos-rc3"))
import run as holdout
from footprint_mac import attach, image_capacity
from eligibility import inventory, xattr_names

bench = holdout.bench
GIB = 1 << 30
ANTON_BASE_COMMIT = 'ca43300bcec8f8c72829fcc3ee4c5fbdb619318e'
CHECKOUTS = 40


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def host_available(path):
    fs = os.statvfs(path)
    return fs.f_bavail * fs.f_frsize


def detach(image):
    for _ in range(20):
        attached = plistlib.loads(subprocess.check_output(
            ["/usr/bin/hdiutil", "info", "-plist"], timeout=30))["images"]
        owners = [row for row in attached if Path(row["image-path"]).resolve() == image]
        if not owners:
            return
        device = owners[0]["system-entities"][0]["dev-entry"]
        result = subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", device],
                                timeout=30, capture_output=True)
        if not result.returncode:
            return
        time.sleep(0.5)
    result.check_returncode()


def settled(image, mount):
    subprocess.run(["/bin/sync"], check=True, timeout=60)
    detach(image)
    attach(image, mount)
    return image_capacity(mount)


def atomic_json(path, row):
    temp = path.with_suffix(".tmp")
    with temp.open("w") as stream:
        json.dump(row, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def checked_content(root, names):
    count = size = 0
    content, mode_digest = hashlib.sha256(), hashlib.sha256()
    for name in names:
        path = root / os.fsdecode(name)
        info = path.lstat()
        assert stat.S_ISREG(info.st_mode)
        mode = stat.S_IMODE(info.st_mode)
        payload = path.read_bytes()
        assert len(payload) == info.st_size
        size += len(payload)
        count += 1
        mode_digest.update(name + b"\0" + mode.to_bytes(2, "big"))
        prefix = b"100755 " if mode & 0o111 else b"100644 "
        content.update(prefix + name + b"\0" + hashlib.sha256(payload).digest())
    assert (count, size, content.hexdigest()) == (holdout.FILES, holdout.BYTES, holdout.FIXTURE_MANIFEST)
    return {"files": count, "logical_bytes": size, "manifest": content.hexdigest(),
            "permission_manifest": mode_digest.hexdigest()}


def clones(root, names):
    return tuple(bench.apfs_stream(root / os.fsdecode(name))[0] for name in names)


def index_info(path):
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode)
    with path.open("rb") as stream:
        magic, version, entries = struct.unpack(">4sII", stream.read(12))
    assert magic == b"DIRC" and entries == holdout.FILES
    return {"bytes": info.st_size, "allocated_bytes": info.st_blocks * 512,
            "version": version, "entries": entries}


def child_cpu():
    value = resource.getrusage(resource.RUSAGE_CHILDREN)
    return value.ru_utime + value.ru_stime


def trial(a, arm, row, base, image, root, checkpoint):
    profile, repo, home, state = (root / name for name in ("profile", "fixture", "home", "anton"))
    if a.primary_group:
        os.chown(root, -1, os.getegid())
        assert root.stat().st_gid == os.getegid()
    if a.external_home:
        home = base / "home"
    row["volume_root_owner_group"] = [root.stat().st_uid, root.stat().st_gid]
    ready = root / ".metadata_never_index"
    ready.touch()
    (root / ".fseventsd").mkdir(exist_ok=True)
    (root / ".fseventsd/no_log").touch()
    row["empty_container_bytes"] = settled(image, root)
    home.mkdir()
    trace = base / "anton-trace"
    env = dict(HOME=str(home), PATH=a.path, LANG="C.UTF-8", DO_NOT_TRACK="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", T3CODE_HOME=str(profile),
               STRATA_HOME=str(state), STRATA_TRACE=str(trace), SHELL="/bin/zsh", ZDOTDIR=str(home))
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[key] = str((home if a.external_home else root) / key.lower())

    def command(*args):
        return bench.output(*args, env=env, timeout=120)

    def git(tree, *args):
        return command(a.git, "-C", tree, *args)

    command(a.git, "clone", "--no-local", "--quiet", a.fixture, repo)
    if arm == "anton":
        command(a.anton, "register", repo)
        shim = root / "shim"
        shim.mkdir()
        (shim / "git").symlink_to(a.anton)
        env["PATH"] = str(shim) + ":" + a.path
    (home / ".zprofile").write_text("export PATH=" + shlex.quote(env["PATH"]) + "\n")

    head = git(repo, "rev-parse", "HEAD")
    assert head == a.head and git(repo, "rev-parse", "HEAD^{tree}") == holdout.FIXTURE_TREE
    names = sorted(subprocess.check_output([a.git, "-C", repo, "ls-files", "-z"],
                                           env=env, timeout=30).split(b"\0")[:-1])
    index = git(repo, "ls-files", "--stage", "-z")
    proof = checked_content(repo, names)
    source_clones = clones(repo, names)
    row["source"] = proof
    row["source_eligibility"] = inventory(repo, names)
    row["normal_uid_gid"] = [os.geteuid(), os.getegid()]
    row["source_root_owner_group"] = [repo.stat().st_uid, repo.stat().st_gid]
    row["source_example_owner_group"] = [(repo / os.fsdecode(names[0])).stat().st_uid,
                                         (repo / os.fsdecode(names[0])).stat().st_gid]

    listen = bench.port()
    url = f"http://127.0.0.1:{listen}/.well-known/t3/environment"
    server = [a.t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir", profile,
              "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]
    cache = state / "seeds" if arm == "anton" else profile / "caches/worktree-checkouts"

    def published():
        if arm == "stock":
            assert not cache.exists() or not any(cache.iterdir())
            return []
        if arm == "anton":
            if not cache.is_dir():
                return []
            return sorted(marker.parent / "tree" for marker in cache.glob("*/rust-v1/*/*/index.sha256")
                          if len(marker.parent.name) == 64 and (marker.parent / "tree").is_dir())
        return sorted(marker.parent / "files" for marker in cache.glob("*/*/directories")
                      if len(marker.parent.name) == 57 and (marker.parent / "index").is_file())

    def hits():
        return trace.read_text().splitlines().count("seed-hit") if trace.exists() else 0

    def rpc(tag, payload):
        params = dict(port=listen, token=token, tag=tag, payload=payload)
        response = json.loads(bench.output(a.node, bench.BENCH / "rpc.mjs", input=json.dumps(params),
                                           env=env, timeout=120))
        assert response["_tag"] == "Success", tag
        return response["value"]

    enabled = arm == "builtin"
    with bench.service(server, base / "initial-server.log", repo, env) as process:
        descriptor = bench.wait(url, process)
        assert descriptor["capabilities"]["fastWorktreeCheckout"] is True
        row["server_version"] = descriptor["serverVersion"]
        scopes = ("source-control:write", "filesystem:read", "orchestration:read", "settings:write")
        token = command(a.t3, "auth", "session", "issue",
                        *(value for scope in scopes for value in ("--scope", scope)),
                        "--ttl", "15m", "--token-only", "--base-dir", profile)
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is False
        if enabled:
            assert rpc("server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})[
                "fastWorktreeCheckout"] is True
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is enabled
        assert not published() and not hits()
    assert (profile / "userdata/statev2.sqlite").is_file()
    row["initial_source_profile_bytes"] = settled(image, root)
    checkpoint()
    print(arm, "baseline", row["initial_source_profile_bytes"], flush=True)

    def worktrees():
        listing = git(repo, "worktree", "list", "--porcelain", "-z")
        return {line[9:] for line in listing.split("\0") if line.startswith("worktree ")}

    prime_branch = "bench-prime"
    prime_start = time.monotonic_ns()
    cpu_start = child_cpu()
    with bench.service(server, base / "priming-server.log", repo, env) as process:
        assert bench.wait(url, process)["serverVersion"] == row["server_version"]
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is enabled
        assert not published() and not hits() and worktrees() == {str(repo)}
        create_start = time.monotonic_ns()
        response = rpc("vcs.createWorktree", {"cwd": str(repo), "refName": "main",
                                              "newRefName": prime_branch, "path": None})
        create_end = time.monotonic_ns()
        prime = Path(response["worktree"]["path"]).resolve(strict=True)
        assert prime.parent == profile / "worktrees/fixture"
        assert git(prime, "rev-parse", "HEAD") == head
        assert git(prime, "branch", "--show-current") == prime_branch
        assert not git(prime, "status", "--porcelain=v1", "--untracked-files=all")
        if arm == "anton":
            warm_start, warm_cpu = time.monotonic_ns(), child_cpu()
            reports = [json.loads(line) for line in command(a.anton, "warm").splitlines()]
            row["explicit_warm"] = {"elapsed_ms": (time.monotonic_ns()-warm_start)/1e6,
                                    "child_cpu_ms": (child_cpu()-warm_cpu)*1e3}
            assert reports == [{"requested_warm": True}, {"warm": True}]
            row["priming_warm_reports"] = reports
        payload = None
        payload_clones, shared_names = (), set()
        if arm == "stock":
            assert not published()
            ready = time.monotonic_ns()
        else:
            deadline = time.monotonic() + 60
            while not published() and time.monotonic() < deadline:
                time.sleep(0.02)
            payload, = published()
            ready = time.monotonic_ns()
            assert checked_content(payload, names) == proof
            payload_streams = tuple(bench.apfs_stream(payload / os.fsdecode(name)) for name in names)
            payload_clones = tuple(stream[0] for stream in payload_streams)
            shared_names = [name for name, x, y in zip(names, source_clones, payload_clones) if x == y]
            row["source_to_seed"] = {
                "files": len(shared_names),
                "logical_bytes": sum((repo / os.fsdecode(name)).stat().st_size for name in shared_names),
                "allocated_bytes": sum(stream[1] for stream, x, y in zip(payload_streams, source_clones, payload_clones) if x == y),
                "payload_allocated_bytes": sum(stream[1] for stream in payload_streams),
                "shared_paths_sha256": hashlib.sha256(b"\0".join(shared_names)).hexdigest(),
            }
            assert not any(x == y for x, y in zip(clones(prime, names), payload_clones))
        assert not hits()
        remove_start = time.monotonic_ns()
        rpc("vcs.removeWorktree", {"cwd": str(repo), "path": str(prime), "force": False})
        git(repo, "branch", "-d", "--", prime_branch)
        remove_end = time.monotonic_ns()
        assert not prime.exists() and worktrees() == {str(repo)}
        assert not git(repo, "branch", "--list", prime_branch)
        assert published() == ([payload] if payload else [])

    row["priming"] = {"cold_rpc_ms": (create_end-create_start)/1e6,
                      "cache_ready_after_rpc_ms": (ready-create_end)/1e6,
                      "remove_rpc_and_branch_ms": (remove_end-remove_start)/1e6,
                      "lifecycle_elapsed_ms": (time.monotonic_ns()-prime_start)/1e6,
                      "child_cpu_ms": (child_cpu()-cpu_start)*1e3,
                      "only_source_registered": True, "priming_branch_removed": True}
    if payload:
        row["cache_payload"] = proof
        row["source_seed_sample_xattrs"] = {label: xattr_names(path / "pnpm-lock.yaml")
                                           for label, path in (("source", repo), ("seed", payload))}
        row["cache_index"] = index_info(payload.parent / "index")
    row["prepared_source_profile_cache_bytes"] = settled(image, root)
    checkpoint()
    print(arm, "prepared", row["prepared_source_profile_cache_bytes"], flush=True)

    trees = []
    with bench.service(server, base / "measured-server.log", repo, env) as process:
        assert bench.wait(url, process)["serverVersion"] == row["server_version"]
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is enabled
        assert published() == ([payload] if payload else []) and not hits() and worktrees() == {str(repo)}
        for i in range(a.checkouts):
            branch = f"bench-{i:02d}"
            ready_before = published()
            hit_before = hits()
            started = time.monotonic_ns()
            response = rpc("vcs.createWorktree", {"cwd": str(repo), "refName": "main",
                                                  "newRefName": branch, "path": None})
            finished = time.monotonic_ns()
            tree = Path(response["worktree"]["path"]).resolve(strict=True)
            assert tree.parent == profile / "worktrees/fixture" and tree not in trees
            trees.append(tree)
            status_start = time.monotonic_ns()
            status = git(tree, "status", "--porcelain=v1", "--untracked-files=all")
            status_ms = (time.monotonic_ns() - status_start) / 1e6
            assert ready_before == published() == ([payload] if payload else []) and not status
            assert git(tree, "rev-parse", "HEAD") == head
            assert git(tree, "branch", "--show-current") == branch
            assert git(tree, "ls-files", "--stage", "-z") == index
            assert checked_content(tree, names) == proof
            tree_clones = clones(tree, names)
            shared = sum(x == y for x, y in zip(tree_clones, payload_clones))
            assert shared == (holdout.FILES if payload else 0), (arm, i, shared, hits(), git(tree, "status", "--porcelain=v1"))
            source_shared = sum(x == y for x, y in zip(tree_clones, source_clones))
            assert source_shared == len(shared_names)
            traced = hits() - hit_before
            assert traced == int(arm == "anton")
            linked_index = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "index"))
            row["requests"].append(dict(git_index=index_info(linked_index), index=i, branch=branch, rpc_ms=(finished-started)/1e6,
                                        first_status_ms=status_ms, status=status, head=head, **proof,
                                        observed_cache_hit=bool(payload), anton_seed_hits=traced,
                                        cache_entry_count=len(ready_before), payload_clone_matches=shared,
                                        source_clone_matches=source_shared))
            if (i + 1) % 5 == 0:
                checkpoint()
                print(arm, i + 1, "verified", flush=True)
    assert worktrees() == {str(tree) for tree in [repo, *trees]}
    assert checked_content(repo, names) == proof
    row["completed_container_bytes"] = settled(image, root)
    row["increment_over_source_profile_bytes"] = row["completed_container_bytes"] - row["initial_source_profile_bytes"]
    row["total_above_empty_bytes"] = row["completed_container_bytes"] - row["empty_container_bytes"]
    row["net_priming_bytes"] = row["prepared_source_profile_cache_bytes"] - row["initial_source_profile_bytes"]
    row["growth_after_priming_bytes"] = row["completed_container_bytes"] - row["prepared_source_profile_cache_bytes"]
    cache_files = [item for item in cache.rglob("*") if item.is_file() and not item.is_symlink()]
    row["cache_all_regular_file_logical_bytes"] = sum(item.stat().st_size for item in cache_files)
    assert 0 < row["empty_container_bytes"] < row["initial_source_profile_bytes"]
    if payload:
        assert row["initial_source_profile_bytes"] < row["prepared_source_profile_cache_bytes"]
    assert row["prepared_source_profile_cache_bytes"] < row["completed_container_bytes"] <= 8 * GIB

    relative = next(os.fsdecode(name) for name in (shared_names or names) if name.isascii() and name.endswith(b".ts")
                    and (repo / os.fsdecode(name)).stat().st_size)
    original = (repo / relative).read_bytes()
    edited = trees[-1] / relative
    with edited.open("r+b") as stream:
        stream.write(bytes([original[0] ^ 1]))
    changed = subprocess.check_output([a.git, "-C", trees[-1], "status", "--porcelain=v1", "-z"],
                                      env=env, timeout=30)
    assert changed == b" M " + os.fsencode(relative) + b"\0", changed
    assert all((tree / relative).read_bytes() == original for tree in (repo, payload, trees[0]) if tree is not None)
    git(trees[-1], "restore", "--", relative)
    assert edited.read_bytes() == original and not git(trees[-1], "status", "--porcelain=v1")
    row["post_measure_edit"] = {"path": relative, "was_source_shared": os.fsencode(relative) in shared_names, "git_detected": True, "peer_source_and_cache_unchanged": True,
                                "restored_clean": True}
    assert (profile / "userdata/statev2.sqlite").is_file()
    possible_checkout_cache = list(home.rglob("worktree-checkouts"))
    assert not possible_checkout_cache
    row["accounting_scope_check"] = {
        "external_home": a.external_home,
        "external_checkout_cache": bool(possible_checkout_cache),
        "t3_profile_db": (profile / "userdata/statev2.sqlite").is_file(),
        "checkout_cache_index": bool(payload and (payload.parent / "index").is_file()),
        "source_git_objects": (repo / ".git/objects").is_dir(),
        "all_worktrees_on_volume": all(path.stat().st_dev == root.stat().st_dev for path in trees),
        "external_home_top_level": sorted(p.name for p in home.iterdir() if p.is_dir()),
    }
    row["status"] = "COMPLETE"
    checkpoint()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("t3", "anton", "scratch", "fixture", "output", "t3-archive"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--arm", choices=("anton", "stock", "builtin"), default="anton")
    parser.add_argument("--external-home", action="store_true")
    parser.add_argument("--primary-group", action="store_true")
    parser.add_argument("--checkouts", type=int, default=CHECKOUTS)
    parser.add_argument("--anton-sha256", required=True)
    parser.add_argument("--fixture-bundle", type=Path)
    parser.add_argument("--node", required=True)
    parser.add_argument("--path", required=True)
    a = parser.parse_args()
    for flag in ("t3", "anton", "scratch", "fixture", "t3_archive"):
        setattr(a, flag, getattr(a, flag).resolve(strict=True))
    a.output = a.output.resolve()
    assert not a.output.exists()
    assert platform.system() == "Darwin" and platform.machine() == "arm64"
    assert host_available(a.scratch) >= 12 * GIB
    a.git = shutil.which("git", path=a.path)
    assert a.git
    digest = {name: sha256(getattr(a, name)) for name in ("t3", "t3_archive", "anton")}
    assert digest == {"t3": holdout.SHA256["t3"], "t3_archive": holdout.SHA256["t3_archive"],
                      "anton": a.anton_sha256}
    versions = {name: bench.output(getattr(a, name), "--version") for name in ("t3", "anton")}
    assert versions == {"t3": "t3 v0.1.14-nightly.20261128.5399", "anton": "strata-worktrees 0.2.0-rc.4"}
    bundle = sha256(a.fixture_bundle) if a.fixture_bundle else None
    assert bundle is None or bundle == holdout.FIXTURE_BUNDLE
    a.head = bench.output(a.git, "-C", a.fixture, "rev-parse", "HEAD")
    assert bench.output(a.git, "-C", a.fixture, "rev-parse", "HEAD^{tree}") == holdout.FIXTURE_TREE
    assert bench.manifest(a.fixture) == holdout.FIXTURE_MANIFEST
    result = dict(status="RUNNING", initial_host_available_bytes=host_available(a.scratch),
                  image_limit_bytes=8*GIB, platform="arm64 APFS",
                  macos=bench.output("/usr/bin/sw_vers", "-productVersion"),
                  git=bench.output(a.git, "--version"),node=bench.output(a.node, "--version"),
                  versions=versions, sha256=digest, t3_commit=holdout.T3_COMMIT,
                  anton_base_commit=ANTON_BASE_COMMIT, fixture_tree=holdout.FIXTURE_TREE,
                  fixture_head=a.head, fixture_bundle_sha256=bundle, intended_checkouts=a.checkouts,
                  external_home=a.external_home, volume_primary_group=a.primary_group,
                  preparation="one removed native priming checkout per cache arm", arms=[])

    def checkpoint():
        atomic_json(a.output, result)

    checkpoint()
    for arm in (a.arm,):
        assert host_available(a.scratch) >= 12 * GIB
        row = dict(arm=arm, status="RUNNING", requests=[], host_available_bytes=host_available(a.scratch))
        result["arms"].append(row)
        with tempfile.TemporaryDirectory(prefix=f"capacity-{arm}-", dir=a.scratch) as temp:
            base = Path(temp)
            image = base / "trial.sparseimage"
            mount = base / "volume"
            mount.mkdir()
            bench.output("/usr/bin/hdiutil", "create", "-quiet", "-size", "8g", "-fs", "APFS",
                         "-type", "SPARSE", "-volname", f"AntonForty-{arm}", image, timeout=60)
            try:
                attach(image, mount)
                trial(a, arm, row, base, image, mount, checkpoint)
            except BaseException as error:
                row["failure"] = repr(error)
                trace = base / "anton-trace"
                if trace.exists():
                    row["trace"] = trace.read_text().splitlines()
                for name in ("priming-server", "measured-server"):
                    log_path = base / f"{name}.log"
                    if log_path.exists():
                        row[name] = log_path.read_text(errors="replace")
                row["status"] = result["status"] = "FAILED"
                checkpoint()
                raise
            finally:
                detach(image)
            print(arm, "complete", row["total_above_empty_bytes"], flush=True)
    result["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
