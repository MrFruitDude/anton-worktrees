#!/usr/bin/env python3
"""Compare Git decode and aligned-pack reflink materialization on Btrfs."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capacity as cap

ASSETS = cap.ASSETS
SIZE = 16 << 20
cap.SIZE = SIZE
TREES = 12
ARMS = ("ordinary", "aligned-native", "aligned-clone")
ORDERS = (ARMS, tuple(reversed(ARMS)))


def counters():
    cpu = [resource.getrusage(kind) for kind in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)]
    io = {}
    for line in Path("/proc/self/io").read_text().splitlines():
        key, value = line.split(":")
        if key in {"rchar", "wchar", "read_bytes", "write_bytes", "cancelled_write_bytes"}:
            io[key] = int(value)
    return {
        "wall_ms": time.perf_counter_ns() / 1e6,
        "cpu_user_ms": sum(x.ru_utime for x in cpu) * 1000,
        "cpu_system_ms": sum(x.ru_stime for x in cpu) * 1000,
        **io,
    }


def measure(fn):
    before = counters()
    value = fn()
    after = counters()
    return {key: after[key] - before[key] for key in before}, value


def trial(root, arm, pair, writer):
    env = dict(HOME=str(root / "home"), PATH="/usr/bin:/bin", LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    Path(env["HOME"]).mkdir()
    repo = root / "source"
    cap.command(["chattr", "+m", root], env)
    timings = {}
    start_to_final = time.monotonic_ns()

    def git(path, *args, **kwargs):
        return cap.git(env, path, *args, stdout=subprocess.PIPE, **kwargs)

    def prepare():
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main", "--object-format=sha1")
        git(repo, "config", "gc.auto", "0")
        for index, name in enumerate(ASSETS):
            (repo / name).write_bytes(random.Random(pair*10 + index).randbytes(SIZE))
        (repo / "notes.txt").write_text("non-asset Git object\n")
        (repo / "asset-link").symlink_to(ASSETS[0])
        git(repo, "add", ".")
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "fixture")
        return {git(repo, "rev-parse", f"HEAD:{name}").decode().strip(): repo / name for name in ASSETS}

    timings["prepare_fixture"], blobs = measure(prepare)
    expected = {path.name: cap.sha(path) for path in blobs.values()}
    head = git(repo, "rev-parse", "HEAD").strip()
    expected_index = git(repo, "ls-files", "--stage", "-z")
    pending = root / "pending.pack"

    def generate():
        if arm != "ordinary":
            manifest = root / "manifest.tsv"
            manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in blobs.items()))
            raw = cap.command([writer, pending, manifest], env, stdout=subprocess.PIPE)
            manifest.unlink()
            return raw
        with pending.open("wb") as stream:
            cap.git(env, repo, "pack-objects", "--stdout", input=("\n".join(blobs)+"\n").encode(), stdout=stream)
        return b""

    timings["pack_build"], raw = measure(generate)
    by_asset = {name: [] for name in ASSETS}
    if raw:
        timings["pack_span_validation"], spans = measure(lambda: cap.validate_spans(raw, blobs, pending))
        for oid, at, relative, length in spans:
            by_asset[blobs[oid].name].append((at, relative, length))
        assert all(sum(length for _, _, length in rows) == SIZE for rows in by_asset.values())

    def install():
        with pending.open("rb") as stream:
            name = git(repo, "index-pack", "--stdin", "--strict", stdin=stream).decode().strip().split()[-1]
        pack = repo / ".git/objects/pack" / f"pack-{name}.pack"
        index = pack.with_suffix(".idx")
        assert cap.sha(pack) == cap.sha(pending)
        listed = git(repo, "verify-pack", "-v", index).decode()
        assert all(any(line.startswith(oid + " blob ") for line in listed.splitlines()) for oid in blobs)
        for oid in blobs:
            (repo / ".git/objects" / oid[:2] / oid[2:]).unlink()
        pending.unlink()
        return pack, index

    timings["pack_install_and_verify"], (pack, index) = measure(install)
    pack_hash = cap.sha(pack)
    index_hash = cap.sha(index)

    def fsck():
        assert not git(repo, "fsck", "--full").strip()
        for oid, asset in blobs.items():
            assert hashlib.sha256(git(repo, "cat-file", "blob", oid)).hexdigest() == expected[asset.name]

    timings["ordinary_git_interop_validation"], _ = measure(fsck)

    def range_file(source, destination, spans):
        with source.open("rb") as donor, destination.open("w+b") as dest:
            for source_offset, target_offset, length in spans:
                fcntl.ioctl(dest, 0x4020940D, struct.pack("=qQQQ", donor.fileno(), source_offset, length, target_offset))
            assert os.fstat(dest.fileno()).st_size == SIZE

    def whole_file(source, destination):
        with source.open("rb") as donor, destination.open("w+b") as dest:
            fcntl.ioctl(dest, 0x40049409, donor.fileno())

    def prime_source():
        for name, spans in by_asset.items():
            temporary = repo / (name+".stage")
            range_file(pack, temporary, spans)
            assert cap.sha(temporary) == expected[name]
            os.replace(temporary, repo / name)
        assert not git(repo, "status", "--porcelain=v1")

    if arm == "aligned-clone":
        timings["prime_existing_source"], _ = measure(prime_source)

    def check_tree(path, branch, dirty=None):
        assert git(path, "rev-parse", "HEAD").strip() == head
        assert git(path, "branch", "--show-current").decode().strip() == branch
        assert git(path, "ls-files", "--stage", "-z") == expected_index
        assert (path/"notes.txt").read_text() == "non-asset Git object\n"
        assert os.readlink(path/"asset-link") == ASSETS[0]
        if dirty is None:
            assert all(cap.sha(path/name) == expected[name] for name in ASSETS)
        else:
            assert all(cap.sha(path/name) == expected[name] for name in ASSETS if name != dirty)
            assert cap.sha(path/dirty) != expected[dirty]

    checkouts = []
    rows = []

    def create(path, branch, direct_pack):
        if arm != "aligned-clone":
            git(repo, "worktree", "add", "-q", "-b", branch, path, "HEAD")
            return
        git(repo, "worktree", "add", "--no-checkout", "-q", "-b", branch, path, "HEAD")
        git(path, "read-tree", "HEAD")
        git(path, "checkout-index", "--", "notes.txt", "asset-link")
        for name, spans in by_asset.items():
            if direct_pack:
                range_file(pack, path / name, spans)
            else:
                whole_file(checkouts[0] / name, path / name)
        git(path, "update-index", "-q", "--refresh", "--force-write-index")

    for i in range(TREES):
        path = root / f"worktree-{i}"
        branch = f"bench-{i}"
        create_metrics, _ = measure(lambda: create(path, branch, i == 0))
        status_metrics, status = measure(lambda: git(path, "status", "--porcelain=v1"))
        assert status == b""
        check_tree(path, branch)
        checkouts.append(path)
        rows.append({"branch":branch, "create":create_metrics, "first_status":status_metrics,
                     "manifest_verified":True})

    timings["writeback"], _ = measure(lambda: cap.flush(root))
    storage = cap.capacity([repo, *checkouts], pack, index)
    if arm == "aligned-clone":
        assert storage["asset_worktree_union_bytes"] == len(ASSETS) * SIZE
        assert storage["pack_worktree_overlap_bytes"] == len(ASSETS) * SIZE
        pack_map = cap.maps(pack)
        for path in [repo, *checkouts]:
            for name, spans in by_asset.items():
                file_map = cap.maps(path / name)
                for offset, work, length in spans:
                    assert cap.mapped_pieces(file_map, work, length) == cap.mapped_pieces(pack_map, offset, length)
    else:
        assert storage["pack_worktree_overlap_bytes"] == 0
    end_to_final_ms = (time.monotonic_ns() - start_to_final) / 1e6

    # A separate 13th checkout measures the edit before any external status.
    control = root / "edit-control"
    create(control, "probe", False)
    name = ASSETS[0]
    asset = control / name
    original_stat = asset.stat()
    with asset.open("r+b") as handle:
        old = handle.read(1)
        handle.seek(0)
        handle.write(bytes([old[0] ^ 1]))
    os.utime(asset, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    edited = asset.stat()
    assert edited.st_size == original_stat.st_size and edited.st_mtime_ns == original_stat.st_mtime_ns
    status = git(control, "--no-optional-locks", "status", "--porcelain=v1")
    assert status == f" M {name}\n".encode()
    check_tree(control, "probe", dirty=name)
    for path in [repo, *checkouts]:
        assert cap.sha(path / name) == expected[name] and not git(path, "status", "--porcelain=v1")
    assert cap.sha(pack) == pack_hash and cap.sha(index) == index_hash
    git(repo, "worktree", "remove", "--force", control)
    return dict(arm=arm, pair=pair, timings=timings, checkouts=rows, after=storage,
                wall_through_storage_and_verification_ms=end_to_final_ms,
                pack_sha256=pack_hash, first_status_detected_same_size_restored_mtime=True,
                peers_unchanged=len(checkouts)+1, git_index_entries_verified=True, fsck_verified=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "scratch", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    args = parser.parse_args()
    args.writer = args.writer.resolve(strict=True)
    assert subprocess.check_output(["findmnt","-no","FSTYPE","-T",args.scratch],text=True).strip()=="btrfs"
    assert shutil.disk_usage(args.scratch).free > 3 * (1 << 30)
    result = dict(status="RUNNING", orders=ORDERS, bytes_per_asset=SIZE, asset_count=len(ASSETS),
                  worktrees=TREES, writer_sha256=cap.sha(args.writer), filesystem="btrfs",
                  git=subprocess.check_output(["git","--version"],text=True).strip(), arms=[])
    with tempfile.TemporaryDirectory(prefix="pack-checkout-control-",dir=args.scratch) as path:
        control = Path(path)/"io"
        def control_io():
            with control.open("wb") as stream:
                stream.write(random.Random(2).randbytes(2 << 20))
                stream.flush()
                os.fsync(stream.fileno())
            assert len(control.read_bytes()) == 2 << 20
        result["io_positive_control"], _ = measure(control_io)
        assert result["io_positive_control"]["write_bytes"] >= 2 << 20
        assert result["io_positive_control"]["rchar"] >= 2 << 20
    for pair, order in enumerate(ORDERS, 1):
        for arm in order:
            print(pair, arm, flush=True)
            with tempfile.TemporaryDirectory(prefix="pack-checkout-",dir=args.scratch) as path:
                loaded = os.getloadavg()
                row = trial(Path(path), arm, pair, args.writer)
                row.update(load_before=loaded,load_after=os.getloadavg())
                result["arms"].append(row)
            args.output.write_text(json.dumps(result,indent=2)+"\n")
    result["status"]="COMPLETE"
    args.output.write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    main()
