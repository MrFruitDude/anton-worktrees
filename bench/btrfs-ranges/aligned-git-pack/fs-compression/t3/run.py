#!/usr/bin/env python3
"""Compare native T3 checkout and post-checkout sharing of compressed source."""
import argparse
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
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
BENCH = HERE.parents[3]
sys.path[:0] = [str(BENCH), str(HERE.parents[1])]
import capacity as cap
from thread_open import browser, port, service, wait
from thread_open_holdout import insert_transcripts, manifest, sha
from t3_large_linux import NODE_RPC, PersistentRpc, make_env, output

encoded = runpy.run_path(str(HERE.parent / "run.py"))["encoded"]
measure = runpy.run_path(str(HERE.parents[1] / "checkout/run.py"))["measure"]
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
ORDERS = (("stock", "aligned"), ("aligned", "stock"))
COPIES = 12


def git(env, repo, *args, **kwargs):
    return cap.git(env, repo, *args, stdout=subprocess.PIPE, **kwargs)


def selection(bundle, folder):
    source = folder / "selection"
    subprocess.run(["git", "clone", "-q", "--bare", bundle, source], check=True)
    run = lambda *argv: subprocess.check_output(["git", "-C", source, *argv])
    assert run("rev-parse", "main^{tree}").decode().strip() == TREE
    candidates = {}
    for row in run("ls-tree", "-lrz", "main").split(b"\0"):
        if row:
            header, path = row.split(b"\t", 1)
            mode, kind, oid, size = header.split()
            if mode in (b"100644", b"100755") and path.endswith((b".ts", b".tsx")):
                candidates[oid.decode()] = (int(size), path.decode(), mode.decode())
    result, payloads = {}, {}
    for oid, (size, path, mode) in sorted(candidates.items(), key=lambda item: (-item[1][0], item[0]))[:8]:
        data = run("cat-file", "blob", oid)
        assert len(data) == size
        result[oid] = dict(size=size, source_path=path, sha256=hashlib.sha256(data).hexdigest(), mode=mode)
        payloads[oid] = data
    previous = json.loads((HERE.parent / "results.json").read_text())["runs"][0]["files"]
    assert previous == {oid: {k:v for k,v in row.items() if k != "mode"} for oid,row in result.items()}
    return result, payloads


def profile(root, arm, args, files, payload):
    root.mkdir()
    env = make_env(root, "/usr/bin/git", root / "no-adapter-state")
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    assert shutil.which("git", path=env["PATH"]) == "/usr/bin/git"
    repo, t3_home = root / "fixture", Path(env["T3CODE_HOME"])
    timings = {}
    start_lifecycle = time.perf_counter_ns()

    def prepare():
        repo.mkdir()
        git(env, repo, "init", "-q", "-b", "main", "--object-format=sha1")
        git(env, repo, "config", "gc.auto", "0")
        for oid, info in files.items():
            p = repo / oid
            p.write_bytes(payload[oid])
            p.chmod(0o755 if info["mode"] == "100755" else 0o644)
        git(env, repo, "add", ".")
        git(env, repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "fixture")
        return git(env, repo, "rev-parse", "HEAD").strip().decode()

    timings["fixture_preparation"], head = measure(prepare)
    canonical = manifest(repo)
    index_expected = git(env, repo, "ls-files", "--stage", "-z")
    temp = root / "new.pack"
    spans = []

    direct = arm in ("clone-layout", "pack-readback")
    aligned = arm == "aligned" or direct

    def generate():
        if aligned:
            inputs = root / "inputs.tsv"
            inputs.write_text("".join(f"{oid}\t{repo / oid}\n" for oid in files))
            flags = ["--" + arm] if direct else []
            rows = cap.command([args.writer, *flags, temp, inputs], env, stdout=subprocess.PIPE).decode().splitlines()
            inputs.unlink()
            return [(oid, int(pos), int(offset), int(size))
                    for oid, pos, offset, size in (row.split("\t") for row in rows)]
        with temp.open("wb") as stream:
            cap.git(env, repo, "pack-objects", "--stdout",
                    input=("\n".join(files) + "\n").encode(), stdout=stream)
        return []

    timings["pack_build"], spans = measure(generate)
    assert bool(spans) == aligned

    def install():
        expected_digest = sha(temp)
        if getattr(args, "compare_layout", False) or getattr(args, "compare_readback", False):
            packid = git(env, repo, "index-pack", "--strict", temp).decode().split()[-1]
            pack = repo / ".git/objects/pack" / f"pack-{packid}.pack"
            temp.rename(pack)
            temp.with_suffix(".idx").rename(pack.with_suffix(".idx"))
        else:
            with temp.open("rb") as stream:
                packid = git(env, repo, "index-pack", "--stdin", "--strict", stdin=stream).decode().split()[-1]
            pack = repo / ".git/objects/pack" / f"pack-{packid}.pack"
            temp.unlink()
        assert sha(pack) == expected_digest
        for oid in files:
            (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        assert not git(env, repo, "fsck", "--full").strip()
        assert all(hashlib.sha256(git(env, repo, "cat-file", "blob", oid)).hexdigest() == row["sha256"]
                   for oid,row in files.items())
        return pack

    timings["pack_install_and_native_verification"], pack = measure(install)
    pack_digest = sha(pack)
    listen = port()
    url = f"http://127.0.0.1:{listen}"
    command = [args.t3, "--host", "127.0.0.1", "--port", str(listen), "--base-dir",
               t3_home, "--no-browser", "--auto-bootstrap-project-from-cwd", "--log-level", "error"]
    trees, creates = [], []

    def checkout_loop():
        started = time.perf_counter_ns()
        with service(command, root / "t3-server.log", repo, env) as proc:
            descriptor = wait(url + "/.well-known/t3/environment", proc)
            assert descriptor["serverVersion"] == "0.1.14-nightly.20261129.5452"
            assert descriptor["capabilities"].get("fastWorktreeCheckout") is not True
            token = output(args.t3, "auth", "session", "issue", "--base-dir", t3_home,
                           "--scope", "source-control:write", "--scope", "filesystem:read",
                           "--scope", "orchestration:read", "--ttl", "15m", "--token-only", env=env)
            rpc = PersistentRpc(Path("/usr/bin/node"), listen, token, env, args.rpc_js)
            try:
                settings, _, _ = rpc.request("server.getSettings", {})
                assert settings["fastWorktreeCheckout"] is False
                ready = (time.perf_counter_ns() - started) / 1e6
                for i in range(COPIES):
                    branch = f"bench-{i}"
                    window = time.perf_counter_ns()
                    data, rpc_ms, outer_ms = rpc.request("vcs.createWorktree", dict(
                        cwd=str(repo), refName="main", newRefName=branch, path=None))
                    path = Path(data["worktree"]["path"]).resolve(strict=True)
                    status_start = time.perf_counter_ns()
                    status = git(env, path, "status", "--porcelain=v1", "--untracked-files=all")
                    finish = time.perf_counter_ns()
                    assert not status and path.is_relative_to(t3_home) and path not in trees
                    assert git(env, path, "branch", "--show-current").strip().decode() == branch
                    assert git(env, path, "rev-parse", "HEAD").strip().decode() == head
                    assert git(env, path, "ls-files", "--stage", "-z") == index_expected
                    assert manifest(path) == canonical
                    trees.append(path)
                    creates.append(dict(branch=branch, cold=i==0, rpc_ms=rpc_ms, outer_ms=outer_ms,
                                        first_status_ms=(finish-status_start)/1e6,
                                        create_status_ms=(finish-window)/1e6, verified_manifest=canonical))
            finally:
                rpc.close()
        return ready

    timings["packaged_t3_profile_with_validation"], startup_ms = measure(checkout_loop)
    assert not any((t3_home / "caches/worktree-checkouts").rglob("*"))
    assert not (root / "no-adapter-state").exists()

    def share():
        for oid, pos, offset, length in spans:
            if not direct:
                cap.dedupe(pack, pos, length, [(repo / oid, offset)])
        for oid, info in files.items():
            cap.dedupe(repo / oid, 0, info["size"], [(path / oid, 0) for path in trees])

    if aligned or arm == "shared":
        timings["post_checkout_kernel_sharing"], _ = measure(share)
    timings["filesystem_writeback"], _ = measure(lambda: cap.flush(root))
    operational = sum(row["wall_ms"] for name,row in timings.items()
                      if name != "packaged_t3_profile_with_validation")
    operational += startup_ms + sum(row["create_status_ms"] for row in creates)
    end_lifecycle = (time.perf_counter_ns() - start_lifecycle) / 1e6
    mapping = dict(pack=encoded(pack), source={oid: encoded(repo / oid) for oid in files})
    assert mapping["pack"]["any_encoded"] if aligned else any(
        row["any_encoded"] for row in mapping["source"].values())
    if aligned or arm == "shared":
        assert all(row["any_shared"] for row in mapping["source"].values())
    allocated_payload = sum((p/oid).stat().st_blocks*512 for p in [repo,*trees] for oid in files)

    # Keep browser timing separate from publishing pack, worktrees and post-share.
    database, = t3_home.rglob("statev2.sqlite")
    insert_transcripts(database, trees[:4], 12)
    with service(command, root / "t3-browser.log", repo, env) as proc:
        wait(url + "/.well-known/t3/environment", proc)
        pairing = json.loads(output(args.t3, "auth", "pairing", "create", "--json",
                                    "--base-dir", t3_home, env=env))
        cold, warm = browser(SimpleNamespace(chromium="/usr/bin/chromium",
                               chromedriver="/usr/bin/chromedriver", messages=12),
                             root, env, url, pairing["credential"], 12)
    assert len(cold)==4 and len(warm)==12
    assert all(row["href"].split("?",1)[0].endswith(f"/fixture-{row['thread']}")
               for row in cold + warm)

    # Match the published guest protocol and add restored-mtime parity.
    oid = next(iter(files))
    edited = trees[-1] / oid
    original = edited.stat()
    with edited.open("r+b") as stream:
        old = stream.read(1)
        stream.seek(0)
        stream.write(bytes([old[0]^1]))
    os.utime(edited, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert edited.stat().st_size == original.st_size and edited.stat().st_mtime_ns == original.st_mtime_ns
    assert git(env, trees[-1], "status", "--porcelain=v1") == f" M {oid}\n".encode()
    expected_edit = bytes([payload[oid][0]^1]) + payload[oid][1:]
    assert edited.read_bytes() == expected_edit
    for tree in [repo,*trees[:-1]]:
        assert manifest(tree) == canonical and not git(env, tree, "status", "--porcelain=v1")
    assert sha(pack)==pack_digest and git(env, repo, "cat-file", "blob", oid)==payload[oid]
    git(env, trees[-1], "restore", "--", oid)
    assert manifest(trees[-1])==canonical and not git(env, trees[-1], "status", "--porcelain=v1")
    return dict(arm=arm, head=head, timings=timings, startup_auth_ms=startup_ms, creates=creates,
                operational_ms=operational, actual_profile_wall_ms=end_lifecycle,
                compressed_mappings=mapping, pack_logical_bytes=pack.stat().st_size,
                pack_allocated_bytes=pack.stat().st_blocks*512,
                checkout_allocations_summed_without_sharing_deduction=allocated_payload,
                pack_spans=len(spans), accepted_pack_sharing_bytes=sum(s[-1] for s in spans) if arm == "aligned" else 0,
                cloned_to_pack_during_build=sum(s[-1] for s in spans) if direct else 0,
                accepted_source_sharing_bytes=sum(v["size"] for v in files.values()) * COPIES if aligned or arm == "shared" else 0,
                browser_cold_ms=[r["ms"] for r in cold], browser_warm_ms=[r["ms"] for r in warm],
                clean_content_and_mode_checks=True, restored_mtime_edit_isolated=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "t3", "bundle", "scratch", "output"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--compare-layout", action="store_true")
    parser.add_argument("--compare-readback", action="store_true")
    parser.add_argument("--writer-sha256", help="Match an exact previously built research binary")
    args = parser.parse_args()
    orders = (("stock", "shared", "clone-layout"), ("clone-layout", "shared", "stock")) if args.compare_layout else ORDERS
    if args.compare_readback:
        arms = ("stock", "shared", "pack-readback")
        orders = (arms, arms[::-1])
    assert sha(args.t3) == "bdbc8b5e0ef10a146f212994e1c4c8ab83de31295be35af0981eba886f889533"
    assert sha(args.bundle) == "a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8"
    if args.writer_sha256:
        assert sha(args.writer) == args.writer_sha256
    mount = output("findmnt", "-n", "-o", "FSTYPE,OPTIONS", "-T", args.scratch)
    assert mount.startswith("btrfs ") and "compress=zstd:3" in mount
    assert shutil.disk_usage(args.scratch).free > 1 << 30
    result=dict(status="RUNNING", profiles=[], orders=orders, t3=output(args.t3,"--version"),
                t3_sha256=sha(args.t3), writer_sha256=sha(args.writer), kernel=os.uname().release,
                git=output("git","--version"), filesystem="Btrfs compress=zstd:3")
    with tempfile.TemporaryDirectory(prefix="t3-source-pack-",dir=args.scratch) as folder:
        base = Path(folder)
        args.rpc_js = base / "persistent.mjs"
        args.rpc_js.write_text(NODE_RPC)
        files, payloads = selection(args.bundle, base)
        result["fixture"] = files
        def io_control():
            path=base/"io"
            payload=os.urandom(2<<20)
            with path.open("wb") as fp:
                fp.write(payload)
                fp.flush()
                os.fsync(fp.fileno())
            assert path.read_bytes()==payload
            path.unlink()
        result["io_control"], _ = measure(io_control)
        assert result["io_control"]["write_bytes"] >= 2 << 20
        for bi, order in enumerate(orders,1):
            for pos, arm in enumerate(order,1):
                print(bi,arm,flush=True)
                with tempfile.TemporaryDirectory(prefix="trial-",dir=base) as child:
                    before=os.getloadavg()
                    row=profile(Path(child)/"arm",arm,args,files,payloads)
                    row.update(block=bi,position=pos,load_before=before,load_after=os.getloadavg())
                    result["profiles"].append(row)
                args.output.write_text(json.dumps(result,indent=2)+"\n")
    result["status"]="COMPLETE"
    args.output.write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    main()
