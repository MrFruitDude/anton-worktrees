#!/usr/bin/env python3
"""Measure 40 cold-on-demand T3 checkouts with the runtime HOME off-image."""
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
sys.path.insert(0, str(HERE.parents[1] / "checkout-macos-rc3"))
import run as holdout
from footprint_mac import attach, image_capacity

bench = holdout.bench
GIB = 1 << 30
CHECKOUTS = 40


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


def streams(root, names):
    return tuple(bench.apfs_stream(root / os.fsdecode(name)) for name in names)


def clone_ids(rows):
    return tuple(row[0] for row in rows)


def index_info(path):
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode), path
    with path.open("rb") as file:
        magic, version, entries = struct.unpack(">4sII", file.read(12))
    assert magic == b"DIRC" and entries == holdout.FILES, path
    return dict(bytes=info.st_size, allocated_bytes=info.st_blocks * 512,
                version=version, entries=entries)


def home_inventory(home):
    groups = {name: dict(files=0, logical_bytes=0, allocated_bytes=0)
              for name in (".codex", ".npm", "other")}
    for path in home.rglob("*"):
        metadata = path.lstat()
        if stat.S_ISREG(metadata.st_mode):
            key = path.relative_to(home).parts[0]
            group = groups[key if key in groups else "other"]
            group["files"] += 1
            group["logical_bytes"] += metadata.st_size
            group["allocated_bytes"] += metadata.st_blocks * 512
    return groups


def edit_check(a, git, env, repo, trees, payload, names):
    relative = next(os.fsdecode(name) for name in names
                    if name.isascii() and name.endswith(b".ts") and
                    (repo / os.fsdecode(name)).stat().st_size)
    original = (repo / relative).read_bytes()
    edited = trees[-1] / relative
    peers = [repo, trees[0]] + ([payload] if payload else [])
    initial_id = bench.apfs_stream(edited)[0]
    with edited.open("r+b") as file:
        file.write(bytes([original[0] ^ 1]))
    changed = subprocess.check_output([a.git, "-C", trees[-1], "status", "--porcelain=v1", "-z"],
                                      env=env, timeout=30)
    assert changed == b" M " + os.fsencode(relative) + b"\0", changed
    assert all((tree / relative).read_bytes() == original for tree in peers)
    git(trees[-1], "restore", "--", relative)
    assert edited.read_bytes() == original and not git(trees[-1], "status", "--porcelain=v1")
    assert all((tree / relative).read_bytes() == original for tree in peers)
    return dict(path=relative, initial_clone_id=initial_id, git_detected=True,
                source_and_peer_unchanged=True, cache_unchanged=True if payload else None,
                restored_clean=True)


def child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def trial(a, arm, row, base, image, root, checkpoint):
    profile, repo, state = (root / name for name in ("profile", "fixture", "anton"))
    home = base / "runtime-home"
    started_at = time.monotonic()
    os.chown(root, -1, os.getegid())
    assert root.stat().st_gid == os.getegid()
    row["volume_primary_group"] = root.stat().st_gid
    ready = root / ".metadata_never_index"
    ready.touch()
    (root / ".fseventsd").mkdir(exist_ok=True)
    (root / ".fseventsd/no_log").touch()
    row["empty_container_bytes"] = settled(image, root)
    home.mkdir()
    measured_device, home_device = root.stat().st_dev, home.stat().st_dev
    assert measured_device != home_device
    row["volume_devices"] = dict(home=home_device, measured=measured_device)
    row["phase"] = "empty_settled"
    row["external_home"] = {"empty": home_inventory(home)}
    checkpoint()
    trace = base / "anton-trace"
    env = dict(HOME=str(home), PATH=a.path, LANG="C.UTF-8", DO_NOT_TRACK="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", T3CODE_HOME=str(profile),
               STRATA_HOME=str(state), STRATA_TRACE=str(trace), SHELL="/bin/zsh", ZDOTDIR=str(home))
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env[key] = str(root / key.lower())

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
    source_clones = clone_ids(streams(repo, names))
    row["source"] = proof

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
    measured_device = root.stat().st_dev
    assert home_device != measured_device
    row["volume_devices"]["baseline_measured"] = measured_device
    row["external_home"]["baseline"] = home_inventory(home)
    row["phase"] = "baseline_settled"
    checkpoint()
    print(arm, "baseline", row["initial_source_profile_bytes"], flush=True)

    payload_clones = ()
    source_matches = set()
    payload = None
    trees = []
    with bench.service(server, base / "measured-server.log", repo, env) as process:
        assert bench.wait(url, process)["serverVersion"] == row["server_version"]
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is enabled
        assert not published() and not hits()
        for i in range(CHECKOUTS):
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
            expected = bool(i) and arm != "stock"
            assert bool(ready_before) is expected
            if i == 0 and arm != "stock":
                if arm == "anton":
                    before_warm, cpu = time.monotonic_ns(), child_cpu()
                    reports = [json.loads(line) for line in command(a.anton, "warm").splitlines()]
                    row["explicit_warm"] = {
                        "wall_ms": (time.monotonic_ns() - before_warm) / 1e6,
                        "child_cpu_ms": (child_cpu() - cpu) * 1e3,
                    }
                    assert reports == [{"requested_warm": True}, {"warm": True}]
                    row["cold_warm_reports"] = reports
                deadline = time.monotonic() + 60
                while not published() and time.monotonic() < deadline:
                    time.sleep(0.02)
                payload, = published()
                row["cache_ready_after_first_rpc_ms"] = (time.monotonic_ns() - finished) / 1e6
                assert checked_content(payload, names) == proof

                assert payload.stat().st_dev == measured_device
                payload_streams = streams(payload, names)
                payload_clones = clone_ids(payload_streams)
                source_matches = {name for name, x, y in zip(names, source_clones, payload_clones) if x == y}
                row["source_to_seed"] = dict(
                    files=len(source_matches),
                    allocated_bytes=sum(info[1] for name, info in zip(names, payload_streams) if name in source_matches),
                    logical_bytes=sum((repo / os.fsdecode(name)).stat().st_size for name in source_matches),
                )
                assert len(source_matches) == a.expected_shares, row["source_to_seed"]
                row["published_cache_index"] = index_info(payload.parent / "index")
            after = published()
            assert len(after) == (arm != "stock") and not status
            assert git(tree, "rev-parse", "HEAD") == head
            assert git(tree, "branch", "--show-current") == branch
            assert git(tree, "ls-files", "--stage", "-z") == index
            assert checked_content(tree, names) == proof
            assert tree.stat().st_dev == measured_device
            tree_streams = streams(tree, names)
            tree_clones = clone_ids(tree_streams)
            allocated = sum(item[1] for item in tree_streams)
            private = sum(item[2] for item in tree_streams)
            if expected:
                assert all(item[2] == 0 and (item[3] >= 2 or item[1] == 0)
                           for item in tree_streams)
            else:
                assert all(item[1] == item[2] for item in tree_streams)
            linked_index = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "index"))
            assert linked_index.is_relative_to(repo / ".git/worktrees")
            assert linked_index.stat().st_dev == measured_device
            shared = sum(x == y for x, y in zip(tree_clones, payload_clones))
            assert shared == holdout.FILES * expected
            source_shared = sum(x == y for x, y in zip(tree_clones, source_clones))
            assert source_shared == len(source_matches) * expected
            traced = hits() - hit_before
            assert traced == int(arm == "anton" and expected)
            row["requests"].append(dict(index=i, branch=branch, rpc_ms=(finished-started)/1e6,
                                        first_status_ms=status_ms, status=status, head=head, **proof,
                                        observed_cache_hit=expected, seed_hits=traced,
                                        cache_entry_count=len(after), payload_clone_matches=shared,
                                        source_clone_matches=source_shared,
                                        allocated_payload_bytes=allocated, private_payload_bytes=private,
                                        git_index=index_info(linked_index)))
            row["phase"] = "creating_checkouts"
            row["progress_elapsed_seconds"] = time.monotonic() - started_at
            if (i + 1) % 5 == 0:
                checkpoint()
                print(arm, i + 1, "verified", flush=True)
    linked = git(repo, "worktree", "list", "--porcelain", "-z")
    registered = {line[9:] for line in linked.split("\0") if line.startswith("worktree ")}
    assert registered == {str(tree) for tree in [repo, *trees]}
    assert checked_content(repo, names) == proof
    row["completed_40_container_bytes"] = settled(image, root)
    measured_device = root.stat().st_dev
    assert home_device != measured_device
    row["volume_devices"]["final_measured"] = measured_device
    row["external_home"]["final"] = home_inventory(home)
    row["phase"] = "final_allocation_settled"
    checkpoint()
    assert all(path.stat().st_dev == measured_device for path in
               (repo, repo / ".git", profile / "userdata/statev2.sqlite", *trees))
    assert home.stat().st_dev != root.stat().st_dev
    row["post_measure_edit"] = edit_check(a, git, env, repo, trees, payload, sorted(source_matches) or names)
    row["post_measure_edit"]["was_source_shared"] = os.fsencode(row["post_measure_edit"]["path"]) in source_matches
    row["elapsed_seconds"] = time.monotonic() - started_at
    row["phase"] = "edit_verified"
    row["increment_over_source_profile_bytes"] = row["completed_40_container_bytes"] - row["initial_source_profile_bytes"]
    row["total_above_empty_bytes"] = row["completed_40_container_bytes"] - row["empty_container_bytes"]
    assert 0 < row["empty_container_bytes"] < row["initial_source_profile_bytes"] < row["completed_40_container_bytes"] <= 8 * GIB
    row["status"] = "COMPLETE"
    checkpoint()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("t3", "anton", "scratch", "fixture", "output", "t3-archive"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--expected-shares", type=int, required=True)
    parser.add_argument("--arm", choices=("anton", "stock", "builtin"), default="anton")
    parser.add_argument("--anton-sha256", required=True)
    parser.add_argument("--fixture-bundle", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--node", required=True)
    parser.add_argument("--path", required=True)
    a = parser.parse_args()
    for flag in ("t3", "anton", "scratch", "fixture", "t3_archive"):
        setattr(a, flag, getattr(a, flag).resolve(strict=True))
    a.output = a.output.resolve()
    assert a.output.exists() == a.resume
    assert platform.system() == "Darwin" and platform.machine() == "arm64"
    assert host_available(a.scratch) >= 12 * GIB
    a.git = shutil.which("git", path=a.path)
    assert a.git
    digest = {name: bench.sha(getattr(a, name)) for name in ("t3", "t3_archive", "anton")}
    assert digest == {"t3": holdout.SHA256["t3"], "t3_archive": holdout.SHA256["t3_archive"],
                      "anton": a.anton_sha256}
    versions = {name: bench.output(getattr(a, name), "--version") for name in ("t3", "anton")}
    assert versions == {"t3": "t3 v0.1.14-nightly.20261128.5399", "anton": "strata-worktrees 0.2.0-rc.4"}
    bundle = bench.sha(a.fixture_bundle) if a.fixture_bundle else None
    assert bundle is None or bundle == holdout.FIXTURE_BUNDLE
    a.head = bench.output(a.git, "-C", a.fixture, "rev-parse", "HEAD")
    assert bench.output(a.git, "-C", a.fixture, "rev-parse", "HEAD^{tree}") == holdout.FIXTURE_TREE
    assert bench.manifest(a.fixture) == holdout.FIXTURE_MANIFEST
    result = dict(status="RUNNING", initial_host_available_bytes=host_available(a.scratch),
                  image_limit_bytes=8*GIB, platform="arm64 APFS",
                  macos=bench.output("/usr/bin/sw_vers", "-productVersion"),
                  git=bench.output(a.git, "--version"),node=bench.output(a.node, "--version"),
                  versions=versions, sha256=digest, t3_commit=holdout.T3_COMMIT,
                  anton_experiment_base="63300b5", fixture_tree=holdout.FIXTURE_TREE,
                  fixture_head=a.head, fixture_bundle_sha256=bundle, intended_checkouts=CHECKOUTS,
                  preparation="cold on demand", external_home=True, arms=[])

    if a.resume:
        previous = json.loads(a.output.read_text())
        for key in ("sha256", "fixture_head", "fixture_bundle_sha256", "versions",
                    "git", "node", "external_home", "preparation"):
            assert previous[key] == result[key], key
        assert previous["status"] == "FAILED"
        result["arms"] = [row for row in previous["arms"]
                          if row["status"] == "COMPLETE" and row["scratch_cleaned"]]
        result["failed_attempts"] = [
            dict(arm=row["arm"], phase=row["phase"], verified_checkouts=len(row["requests"]))
            for row in previous["arms"] if row["status"] == "FAILED"]

    def checkpoint():
        atomic_json(a.output, result)

    checkpoint()
    finished = {row["arm"] for row in result["arms"]}
    for arm in (a.arm,):
        if arm in finished:
            continue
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
                row["status"] = result["status"] = "FAILED"
                checkpoint()
                raise
            finally:
                detach(image)
            print(arm, "complete", row["total_above_empty_bytes"], flush=True)
        row["scratch_cleaned"] = not base.exists()
        assert row["scratch_cleaned"]
        checkpoint()
    result["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
