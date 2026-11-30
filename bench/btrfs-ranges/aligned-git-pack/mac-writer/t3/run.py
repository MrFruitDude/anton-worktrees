#!/usr/bin/env python3
"""Test a same-offset WASM object pack through T3's built-in APFS checkout cache."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3]))
from t3_builtin_cache import apfs_stream
from t3_large_linux import NODE_RPC, PersistentRpc
from thread_open import port, service, wait
from thread_open_holdout import sha

PARENTS = HERE.parents
BENCH = PARENTS[3]
IMAGE = BENCH / "apfs-compression/pack/inline/benchmark.py"
APFS = PARENTS[1] / "apfs/run.py"
ORDERS = (("ordinary", "same-offset"), ("same-offset", "ordinary"))
OID = "80b269e8699a1474a460a626623af93f2ff669b2"
WASM_SHA = "5e6a60cdfae2381b695c90d3bac0c039f63974e4c1373403a8cb6b37862133c6"
WASM = "ghostty-vt.wasm"
T3_SHA = "7e5f388e297a4027cb5c14480216a38ee57b5008440fa0ac8dd043d436b9b42d"
PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin"
LIB = ctypes.CDLL(None, use_errno=True)


def output(*command, env=None, **kwargs):
    return subprocess.check_output(command, env=env, **kwargs)


def text(*command, env=None):
    return output(*command, env=env).decode().strip()


def sync(path):
    if LIB.sync_volume_np(os.fsencode(path), 1) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


def trial(base, arm, args, image_class, map_pages):
    image = image_class(base)
    image.attach()
    try:
        root = image.mount
        (root / ".metadata_never_index").touch()
        (root / ".fseventsd").mkdir(exist_ok=True)
        (root / ".fseventsd/no_log").touch()
        sync(root)
        empty = image.settled()
        repo, profile, home = root / "fixture", root / "profile", base / "home"
        repo.mkdir()
        profile.mkdir()
        home.mkdir()
        env = dict(HOME=str(home), PATH=PATH, LANG="C.UTF-8", LC_ALL="C.UTF-8",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", DO_NOT_TRACK="1",
                   T3CODE_HOME=str(profile), SHELL="/bin/zsh", ZDOTDIR=str(home),
                   GIT_AUTHOR_NAME="Fixture", GIT_COMMITTER_NAME="Fixture",
                   GIT_AUTHOR_EMAIL="fixture@example.invalid", GIT_COMMITTER_EMAIL="fixture@example.invalid",
                   GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
        (home / ".zprofile").write_text(f"export PATH={PATH}\n")
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
            env[name] = str(base / name.lower())

        def git(path, *command, **kwargs):
            return output(args.git, "-C", path, *command, env=env, **kwargs)

        now = time.perf_counter_ns
        millis = lambda start: (now() - start) / 1e6
        prep = now()
        git(repo, "init", "-qb", "main", "--object-format=sha1")
        source = repo / WASM
        source.write_bytes(args.asset.read_bytes())
        assert sha(source) == WASM_SHA and source.stat().st_size == 660897
        git(repo, "add", "--", WASM)
        git(repo, "commit", "-qm", "Pinned Ghostty public fixture")
        expected_head = git(repo, "rev-parse", "HEAD").decode().strip()
        expected_index = git(repo, "ls-files", "--stage", "-z")
        assert git(repo, "rev-parse", f"HEAD:{WASM}").decode().strip() == OID
        fixture_ms = millis(prep)
        packdir = repo / ".git/objects/pack"
        packdir.mkdir(exist_ok=True)
        tmp_pack = packdir / "pending.pack"
        pack_start = now()
        spans = []
        if arm == "ordinary":
            with tmp_pack.open("wb") as stream:
                subprocess.run([args.git, "-C", repo, "pack-objects", "--stdout"], env=env,
                               input=(OID + "\n").encode(), stdout=stream, check=True)
        else:
            receipt = output(args.writer, tmp_pack, OID, source, env=env).decode().splitlines()
            for line in receipt:
                oid, pack_at, source_at, length = line.split("\t")
                offset, before, count = int(pack_at), int(source_at), int(length)
                assert oid == OID and offset == before and count > 0 and count % 4096 == 0
                spans.append((offset, count))
            assert spans
        pack_generation_ms = millis(pack_start)
        pack_inode = tmp_pack.stat().st_ino
        install_start = now()
        pack_id = git(repo, "index-pack", "--strict", tmp_pack).decode().strip()
        pack = packdir / f"pack-{pack_id}.pack"
        tmp_pack.rename(pack)
        tmp_pack.with_suffix(".idx").rename(pack.with_suffix(".idx"))
        assert pack.stat().st_ino == pack_inode
        git(repo, "prune-packed")
        assert not (repo / ".git/objects" / OID[:2] / OID[2:]).exists()
        assert list(packdir.glob("*.pack")) == [pack] and list(packdir.glob("*.idx")) == [pack.with_suffix(".idx")]
        assert not git(repo, "fsck", "--full", "--strict")
        assert hashlib.sha256(git(repo, "cat-file", "blob", OID)).hexdigest() == WASM_SHA
        pack_install_ms = millis(install_start)
        pack_digest = sha(pack)
        shared_pages = None
        map_error = None
        if spans:
            try:
                sync(root)
                src_map, pack_map = map_pages(source), map_pages(pack)
                eligible = {i for offset, size in spans for i in range(offset//4096, (offset+size)//4096)}
                shared_pages = sum(src_map[i] == pack_map[i] for i in eligible)
            except OSError as error:
                map_error = {"errno": error.errno, "description": error.strerror}

        def published():
            return [p.parent / "files" / WASM
                    for p in (profile / "caches/worktree-checkouts").glob("*/*/directories")
                    if (p.parent / "index").is_file() and (p.parent / "files" / WASM).is_file()]

        server_port = port()
        url = f"http://127.0.0.1:{server_port}"
        cmd = [args.t3, "--host", "127.0.0.1", "--port", str(server_port),
               "--base-dir", profile, "--no-browser", "--auto-bootstrap-project-from-cwd",
               "--log-level", "error"]
        rows, trees = [], []
        ready = None
        with service(cmd, base / "server.log", repo, env) as proc:
            descriptor = wait(url + "/.well-known/t3/environment", proc)
            assert descriptor["capabilities"].get("fastWorktreeCheckout") is True
            assert descriptor["serverVersion"] == "0.1.14-nightly.20261129.5452"
            token = text(args.t3, "auth", "session", "issue", "--base-dir", profile,
                         "--scope", "source-control:write", "--scope", "filesystem:read",
                         "--scope", "orchestration:read", "--scope", "settings:write",
                         "--ttl", "15m", "--token-only", env=env)
            rpc = PersistentRpc(args.node, server_port, token, env, args.rpc_js)
            try:
                assert rpc.request("server.getSettings", {})[0]["fastWorktreeCheckout"] is False
                assert rpc.request("server.updateSettings",
                                   {"patch": {"fastWorktreeCheckout": True}})[0]["fastWorktreeCheckout"] is True
                assert rpc.request("server.getSettings", {})[0]["fastWorktreeCheckout"] is True
                assert not published()
                for index in range(4):
                    branch = f"bench-{index}"
                    previous = published()
                    start = now()
                    data, rpc_ms, _ = rpc.request("vcs.createWorktree", {
                        "cwd": str(repo), "refName": "main", "newRefName": branch, "path": None,
                    })
                    tree = Path(data["worktree"]["path"]).resolve(strict=True)
                    status_start = now()
                    status = git(tree, "status", "--porcelain=v1", "--untracked-files=all")
                    end = now()
                    assert not status and tree.is_relative_to(profile) and tree not in trees
                    if index == 0:
                        started = now()
                        limit = time.monotonic() + 4
                        while not published() and time.monotonic() < limit:
                            time.sleep(0.025)
                        ready = millis(started)
                    cache = published()
                    assert len(cache) <= 1
                    hit = bool(previous and any(apfs_stream(p)[0] == apfs_stream(tree / WASM)[0]
                                                for p in previous))
                    assert sha(tree / WASM) == WASM_SHA
                    assert git(tree, "rev-parse", "HEAD").decode().strip() == expected_head
                    assert git(tree, "ls-files", "--stage", "-z") == expected_index
                    assert git(tree, "branch", "--show-current").decode().strip() == branch
                    assert (tree / WASM).stat().st_mode & 0o777 == source.stat().st_mode & 0o777
                    rows.append(dict(branch=branch, cold=index==0, rpc_ms=rpc_ms,
                                     first_status_ms=(end-status_start)/1e6,
                                     create_and_status_ms=(end-start)/1e6,
                                     cache_published_before=bool(previous),
                                     cache_published_after=bool(cache),
                                     cache_clone_hit=hit, manifest_and_clean_verified=True))
                    trees.append(tree)
            finally:
                rpc.close()

        cache = published()
        assert all(sha(p) == WASM_SHA for p in cache)
        sync(root)
        retained = image.settled()
        def edit_probe(wait_for_later_second):
            tree = trees[-1]
            changed = tree / WASM
            assert sha(changed) == WASM_SHA
            before = changed.stat()
            cached = git(tree, "ls-files", "--debug", "--", WASM).decode()
            if wait_for_later_second:
                while time.time_ns() // 10**9 <= before.st_ctime_ns // 10**9:
                    time.sleep(.02)
            with changed.open("r+b") as out:
                first = out.read(1)
                out.seek(0)
                out.write(bytes([first[0]^1]))
            os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = changed.stat()
            assert after.st_mtime_ns == before.st_mtime_ns and after.st_size == before.st_size
            expected = bytes([first[0]^1]) + args.asset.read_bytes()[1:]
            assert changed.read_bytes() == expected
            status = git(tree, "status", "--porcelain=v1")
            assert status in (b"", f" M {WASM}\n".encode())
            for peer in [repo, *trees[:-1]]:
                assert sha(peer / WASM) == WASM_SHA and not git(peer, "status", "--porcelain=v1")
            assert all(sha(p) == WASM_SHA for p in cache)
            assert sha(pack) == pack_digest
            git(tree, "restore", "--", WASM)
            restored_by_git_restore = sha(changed) == WASM_SHA
            if not restored_by_git_restore:
                changed.unlink()
                git(tree, "checkout-index", "--", WASM)
            restored_status = git(tree, "status", "--porcelain=v1")
            assert sha(changed) == WASM_SHA, (status, restored_status, cached)
            if restored_status:
                git(tree, "update-index", "-q", "--refresh", "--force-write-index")
            assert not git(tree, "status", "--porcelain=v1"), (status, restored_status, cached)
            return dict(wait_for_later_second=wait_for_later_second,
                        default_git_status=status.decode(), detected=bool(status),
                        ctime_before_ns=before.st_ctime_ns, ctime_after_ns=after.st_ctime_ns,
                        same_ctime_second=before.st_ctime_ns//10**9 == after.st_ctime_ns//10**9,
                        mtime_ns=before.st_mtime_ns, index_entry_before=cached,
                        git_restore_recovered_original=restored_by_git_restore,
                        status_after_restore_or_recheckout=restored_status.decode(),
                        same_size_exact_mtime_verified=True, source_siblings_pack_cache_unchanged=True)

        edits = [edit_probe(False), edit_probe(True)]
        assert not git(repo, "fsck", "--full", "--strict")
        return dict(arm=arm, head=expected_head, fixture_ms=fixture_ms,
                    pack_generation_ms=pack_generation_ms, pack_install_ms=pack_install_ms,
                    pack_sha256=pack_digest, pack_logical_bytes=pack.stat().st_size,
                    pack_index_bytes=pack.with_suffix(".idx").stat().st_size,
                    aligned_receipt_pages=sum(size//4096 for _, size in spans),
                    physical_same_offset_pages=shared_pages, physical_mapping_error=map_error,
                    empty_volume_bytes=empty, retained_volume_bytes=retained,
                    retained_volume_delta_bytes=retained-empty, native_cache_payloads=len(cache),
                    after_cold_status_wait_for_published_cache_ms=ready,
                    creates=rows, restored_mtime_probes=edits,
                    source_siblings_pack_cache_unchanged=True)
    finally:
        image.detach()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "t3-archive", "writer", "asset", "scratch", "output"):
        parser.add_argument("--"+name, required=True, type=Path)
    args=parser.parse_args()
    for name in ("t3","t3_archive","writer","asset","scratch"):
        setattr(args,name,getattr(args,name).resolve(strict=True))
    args.git = Path(shutil.which("git", path=PATH))
    args.node = Path(shutil.which("node", path=PATH))
    assert sha(args.t3) == T3_SHA and sha(args.asset) == WASM_SHA
    assert sha(args.t3_archive) == "9fd6e418330d7a351ed1ea8f7401a362e3c751e41e4bced252fdec1832906b5d"
    image = runpy.run_path(str(IMAGE))["Image"]
    mapper = runpy.run_path(str(APFS))["map_pages"]
    result = dict(status="RUNNING", asset=WASM, asset_sha256=WASM_SHA, asset_oid=OID,
                  t3=text(args.t3,"--version"), t3_sha256=sha(args.t3),
                  writer_sha256=sha(args.writer), filesystem="APFS",
                  model=text("/usr/sbin/sysctl","-n","hw.model"),
                  macos=text("/usr/bin/sw_vers","-productVersion"),
                  git=text(args.git,"--version"), orders=ORDERS, profiles=[])

    def checkpoint():
        temp=args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(result,indent=2)+"\n")
        temp.replace(args.output)

    checkpoint()
    with tempfile.TemporaryDirectory(prefix="t3-wasm-image-",dir=args.scratch) as staging:
        args.rpc_js=Path(staging)/"connection.mjs"
        args.rpc_js.write_text(NODE_RPC)
        for block, order in enumerate(ORDERS,1):
            for position, arm in enumerate(order,1):
                print(block,arm,flush=True)
                with tempfile.TemporaryDirectory(prefix="profile-",dir=staging) as folder:
                    row=trial(Path(folder), arm, args, image, mapper)
                    row.update(block=block, position=position)
                    result["profiles"].append(row)
                    checkpoint()
    result["status"]="COMPLETE"
    checkpoint()


if __name__=="__main__":
    main()
