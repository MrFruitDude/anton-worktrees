#!/usr/bin/env python3
"""Compare two private cache preparations in packaged T3 .5413."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

from t3_builtin_cache import apfs_stream, BENCH, output, port, service, wait
from footprint_mac import attach, image_capacity

TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
MANIFEST = "07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863"
T3_SHA = "d87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe"
T3_ARCHIVE_SHA = "7de6e07724b864e2f0f25df27adb819c54f371041e04ad4fa3672e0fb4969331"
BUNDLE_SHA = "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.listxattr.restype = ctypes.c_ssize_t


def content(root, names):
    checksum = hashlib.sha256()
    sizes = []
    modes = []
    for name in names:
        path = root / os.fsdecode(name)
        st = path.lstat()
        assert stat.S_ISREG(st.st_mode), path
        prefix = b"100755 " if st.st_mode & 0o111 else b"100644 "
        data = path.read_bytes()
        assert len(data) == st.st_size
        checksum.update(prefix + name + b"\0" + hashlib.sha256(data).digest())
        sizes.append(st.st_size)
        modes.append(stat.S_IMODE(st.st_mode))
    assert (len(names), sum(sizes), checksum.hexdigest()) == (6001, 114354961, MANIFEST)
    return sizes, modes


def xattrs(root, names, sizes):
    aggregate = dict(size_eligible=0, no_xattrs=0, with_provenance=0)
    for name, size in zip(names, sizes):
        if not (4096 <= size <= (16 << 20)):
            continue
        aggregate["size_eligible"] += 1
        path = os.fsencode(root / os.fsdecode(name))
        count = LIBC.listxattr(path, None, 0, 1 | 0x20)
        assert count >= 0, (name, ctypes.get_errno())
        if count == 0:
            aggregate["no_xattrs"] += 1
        else:
            buf = ctypes.create_string_buffer(count)
            assert LIBC.listxattr(path, buf, count, 1 | 0x20) == count
            aggregate["with_provenance"] += b"com.apple.provenance" in buf.raw.split(b"\0")
    return aggregate


def stream(root, names):
    return [apfs_stream(root / os.fsdecode(name)) for name in names]


def compare(current, other):
    return sum(a[0] == b[0] for a, b in zip(current, other))


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for buf in iter(lambda: f.read(1 << 20), b""):
            digest.update(buf)
    return digest.hexdigest()


def detach(mount):
    for _ in range(10):
        args = ["/usr/bin/hdiutil", "detach", "-quiet", str(mount)]
        result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=30)
        if result.returncode == 0:
            return
        time.sleep(0.3)
    result.check_returncode()


def settle(image, mount):
    subprocess.run(["/bin/sync"], check=True, timeout=60)
    detach(mount)
    attach(image, mount)
    return image_capacity(mount)


def same_size_probe(git_bin, tree, relative, peers, env):
    name = os.fsdecode(relative)
    target = tree / name
    original = target.read_bytes()
    before = target.stat()
    assert original and all((p / name).read_bytes() == original for p in peers)
    with target.open("r+b") as f:
        f.write(bytes([original[0] ^ 1]))
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = target.stat()
    assert before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
    assert target.read_bytes() != original
    output_bytes = subprocess.check_output(
        [git_bin, "-C", tree, "status", "--porcelain=v1", "-z"], env=env, timeout=30)
    expected = b" M " + relative + b"\0"
    assert output_bytes in (b"", expected), output_bytes
    assert all((p / name).read_bytes() == original for p in peers)
    with target.open("r+b") as f:
        f.write(original)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert target.read_bytes() == original
    assert not subprocess.check_output(
        [git_bin, "-C", tree, "status", "--porcelain=v1", "-z"], env=env, timeout=30)
    return dict(path=name, exact_mtime_ns_restored=True, same_size=True,
                changed_ctime=before.st_ctime_ns != after.st_ctime_ns,
                git_detected=output_bytes == expected, peers_unchanged=True, restored_clean=True)


def trial(a, arm, row, base, image, root, store):
    home = base / "runtime-home"
    home.mkdir()
    shim = base / "git-bin"
    shim.mkdir()
    (shim / "git").symlink_to(a.shim)
    os.chown(root, -1, os.getegid())
    (root / ".metadata_never_index").touch()
    (root / ".fseventsd").mkdir(exist_ok=True)
    (root / ".fseventsd/no_log").touch()
    row["empty"] = settle(image, root)
    assert root.stat().st_dev != home.stat().st_dev
    assert root.stat().st_gid == os.getegid()

    profile, repo = root / "profile", root / "fixture"
    cache = profile / "caches/worktree-checkouts"
    telemetry = base / "oracle.jsonl"
    search = str(shim) + ":/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
    env = dict(HOME=str(home), ZDOTDIR=str(home), PATH=search, SHELL="/bin/zsh",
               LANG="C.UTF-8", DO_NOT_TRACK="1", T3CODE_HOME=str(profile),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               APFS_PROBE_PROFILE=str(profile), APFS_PROBE_SOURCE=str(repo), APFS_PROBE_GIT=a.git,
               APFS_PROBE_TELEMETRY=str(telemetry), APFS_PROBE_SHARE=str(int(arm == "candidate")))
    for key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[key] = str(home / key.lower())
    (home / ".zprofile").write_text(f"export PATH='{search}'\n")

    def command(*args, **kwargs):
        return output(*args, env=env, timeout=120, **kwargs)

    def git(*args):
        return command(a.git, *args)

    git("clone", "--quiet", "--no-local", a.fixture, repo)
    assert git("-C", repo, "rev-parse", "HEAD^{tree}") == TREE
    head = git("-C", repo, "rev-parse", "HEAD")
    names = sorted(subprocess.check_output([a.git, "-C", repo, "ls-files", "-z"], env=env,
                                           timeout=30).split(b"\0")[:-1])
    sizes, modes = content(repo, names)
    index = git("-C", repo, "ls-files", "--stage", "-z")
    row["source_xattrs"] = xattrs(repo, names, sizes)
    source = stream(repo, names)

    listener = port()
    url = f"http://127.0.0.1:{listener}/.well-known/t3/environment"
    server = [a.t3, "--host", "127.0.0.1", "--port", str(listener), "--base-dir", profile,
              "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]

    def rpc(tag, payload):
        params = dict(port=listener, token=token, tag=tag, payload=payload)
        response = json.loads(command(a.node, BENCH / "rpc.mjs", input=json.dumps(params)))
        assert response["_tag"] == "Success", tag
        return response["value"]

    def published():
        return sorted(p.parent / "files" for p in cache.glob("*/*/directories")
                      if len(p.parent.name) == 57 and (p.parent / "index").is_file())

    with service(server, base / "init.log", repo, env) as process:
        caps = wait(url, process)["capabilities"]
        assert caps["fastWorktreeCheckout"]
        token = command(a.t3, "auth", "session", "issue", "--scope", "source-control:write",
                        "--scope", "filesystem:read", "--scope", "orchestration:read",
                        "--scope", "settings:write", "--ttl", "15m", "--token-only",
                        "--base-dir", profile)
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] is False
        assert rpc("server.updateSettings", {"patch": {"fastWorktreeCheckout": True}})[
            "fastWorktreeCheckout"] is True
    row["baseline"] = settle(image, root)
    print(arm, "baseline", row["baseline"], flush=True)
    store()

    trees = []
    probe_name = next(p for p, size in zip(names, sizes) if p.endswith(b".ts") and 4096 <= size <= 16384)
    with service(server, base / "work.log", repo, env) as process:
        assert wait(url, process)["capabilities"]["fastWorktreeCheckout"]
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"]
        assert not published() and not telemetry.exists()
        for i in range(4):
            branch = f"probe-{i}"
            assert bool(published()) == bool(i)
            start = time.monotonic()
            result = rpc("vcs.createWorktree", {"cwd": str(repo), "refName": "main",
                                                "newRefName": branch, "path": None})
            finished = time.monotonic()
            tree = Path(result["worktree"]["path"]).resolve(strict=True)
            assert tree.parent == profile / "worktrees/fixture" and tree not in trees
            trees.append(tree)
            status_start = time.monotonic()
            assert not git("-C", tree, "status", "--porcelain=v1", "--untracked-files=all")
            first_status_ms = (time.monotonic() - status_start) * 1000
            if i == 0:
                deadline = time.monotonic() + 60
                while not published() and time.monotonic() < deadline:
                    time.sleep(0.02)
                payload, = published()
                row["ready_after_cold_rpc_ms"] = (time.monotonic() - finished) * 1000
                assert payload.parent.parent.parent == cache
                assert content(payload, names) == (sizes, modes)
                ref = stream(payload, names)
                row["oracle"] = [json.loads(line) for line in telemetry.read_text().splitlines()]
                assert len(row["oracle"]) == 1 and row["oracle"][0]["candidate"] == (arm == "candidate")
                row["cache_xattrs"] = xattrs(payload, names, sizes)
                row["cache_source_clone_matches"] = compare(ref, source)
                row["cache_allocated_payload_bytes"] = sum(item[1] for item in ref)
                row["cache_private_payload_bytes"] = sum(item[2] for item in ref)
                row["cache_index_allocated_bytes"] = (payload.parent / "index").stat().st_blocks * 512
                assert not (payload.parent / ".apfs-probe").exists()
            assert git("-C", tree, "rev-parse", "HEAD") == head
            assert git("-C", tree, "branch", "--show-current") == branch
            assert git("-C", tree, "ls-files", "--stage", "-z") == index
            assert content(tree, names) == (sizes, modes)
            current = stream(tree, names)
            shared = compare(current, ref)
            assert shared == (6001 if i else 0)
            assert compare(current, source) == (row["cache_source_clone_matches"] if i else 0)
            row["requests"].append(dict(branch=branch, head=head, cache_matches=shared,
                                        source_matches=compare(current, source),
                                        payload_private_bytes=sum(item[2] for item in current),
                                        create_ms=(finished-start)*1000,
                                        first_status_ms=first_status_ms))
            print(arm, i + 1, "verified", flush=True)
            store()
    assert len(telemetry.read_text().splitlines()) == 1
    linked = git("-C", repo, "worktree", "list", "--porcelain", "-z")
    assert {line[9:] for line in linked.split("\0") if line.startswith("worktree ")} == {
        str(path) for path in [repo, *trees]}
    row["final"] = settle(image, root)
    row["total_above_empty"] = row["final"] - row["empty"]
    row["growth_over_baseline"] = row["final"] - row["baseline"]
    store()
    # Prefer a verified source-shared child for the write-isolation check.
    order = sorted(range(len(names)), key=lambda j: (ref[j][0] != source[j][0], names[j]))
    chosen = next(j for j in order if sizes[j])
    relative = os.fsdecode(names[chosen])
    original = (repo / relative).read_bytes()
    edited = trees[-1] / relative
    with edited.open("r+b") as f:
        f.write(bytes([original[0] ^ 1]))
    modified = subprocess.check_output([a.git, "-C", trees[-1], "status", "--porcelain=v1", "-z"],
                                       env=env, timeout=30)
    assert modified == b" M " + names[chosen] + b"\0"
    assert all((p / relative).read_bytes() == original for p in (repo, payload, trees[1]))
    git("-C", trees[-1], "restore", "--", relative)
    assert edited.read_bytes() == original and not git("-C", trees[-1], "status", "--porcelain=v1")
    row["edit"] = dict(path=relative, was_source_shared=ref[chosen][0] == source[chosen][0],
                       git_detected=True, source_cache_peer_unchanged=True, restored_clean=True)
    with service(server, base / "mtime-probe.log", repo, env) as process:
        assert wait(url, process)["capabilities"]["fastWorktreeCheckout"]
        assert rpc("server.getSettings", {})["fastWorktreeCheckout"] and published() == [payload]
        warm = rpc("vcs.createWorktree", {"cwd": str(repo), "refName": "main",
                                         "newRefName": "same-size-probe", "path": None})
        warm_path = Path(warm["worktree"]["path"]).resolve(strict=True)
        target_name = os.fsdecode(probe_name)
        hit = apfs_stream(warm_path / target_name)[0] == apfs_stream(payload / target_name)[0]
        assert hit
        row["warm_same_size_mtime"] = same_size_probe(
            a.git, warm_path, probe_name, (repo, payload, trees[1]), env)
        row["warm_same_size_mtime"]["cache_hit_probed_path"] = hit
    ordinary = root / "native-git-control"
    git("-C", repo, "worktree", "add", "--quiet", "-b", "native-control", ordinary, "main")
    row["ordinary_git_same_size_mtime"] = same_size_probe(a.git, ordinary, probe_name, (repo,), env)
    git("-C", repo, "worktree", "remove", ordinary)
    git("-C", repo, "branch", "-d", "--", "native-control")
    assert not ordinary.exists()
    row["status"] = "COMPLETE"
    print(arm, "complete", row["total_above_empty"], row["cache_source_clone_matches"], flush=True)
    store()


def run(a):
    assert sha(a.t3) == T3_SHA and sha(a.archive) == T3_ARCHIVE_SHA
    bundle_sha = sha(a.bundle) if a.bundle else None
    if a.bundle:
        assert bundle_sha == BUNDLE_SHA
    result = dict(status="RUNNING", macos=output("/usr/bin/sw_vers", "-productVersion"),
                  t3_version=output(a.t3, "--version"), git=output(a.git, "--version"),
                  t3_sha256=T3_SHA, t3_archive_sha256=T3_ARCHIVE_SHA, fixture_bundle_sha256=bundle_sha,
                  git_shim_sha256=sha(a.shim), compiled_donor_commit=a.donor_commit,
                  launcher_python=sys.executable, arms=[])
    assert result["t3_version"] == "t3 v0.1.14-nightly.20261128.5413"

    def store():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)

    for arm in (("candidate", "control") if a.reverse else ("control", "candidate")):
        row = dict(arm=arm, status="RUNNING", requests=[])
        result["arms"].append(row)
        store()
        with tempfile.TemporaryDirectory(prefix=arm + "-", dir=a.scratch) as work:
            base = Path(work).resolve()
            image, root = base / "trial.sparseimage", base / "volume"
            root.mkdir()
            output("/usr/bin/hdiutil", "create", "-quiet", "-size", "2g", "-fs", "APFS",
                   "-type", "SPARSE", "-volname", f"T3SourceSharing-{arm}", image, timeout=60)
            attach(image, root)
            try:
                trial(a, arm, row, base, image, root, store)
            except BaseException:
                row["status"] = result["status"] = "FAILED"
                store()
                raise
            finally:
                detach(root)
        row["scratch_cleaned"] = not base.exists()
        assert row["scratch_cleaned"]
        store()
    result["status"] = "COMPLETE"
    store()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("t3", "archive", "fixture", "shim", "scratch", "output", "node"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--bundle", type=Path, help="also verify the original fixture bundle")
    parser.add_argument("--git", choices=("/usr/bin/git", "/opt/homebrew/bin/git"), required=True)
    parser.add_argument("--donor-commit", required=True)
    parser.add_argument("--reverse", action="store_true", help="run candidate before control")
    options = parser.parse_args()
    run(options)
