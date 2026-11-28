"""Qualify first and hourly Bun scans over native Btrfs zstd extents."""

import argparse
from contextlib import closing
import fcntl
import io
import json
import os
from pathlib import Path
import random
import resource
import sqlite3
import struct
import subprocess
import tarfile
import tempfile
import time

from bun_maintain import PACKAGE, SIZE, write

SLICE = 64 << 10
ASSETS = 8
ASSET_BYTES = 1 << 20
ENCODED = 0x8
SHARED = 0x2000
MAX_VERIFIED = 8192


def zstd(path, data):
    path.touch()
    os.setxattr(path, "btrfs.compression", b"zstd")
    write(path, data)


def clone(source, target, offset, length):
    with source.open("rb") as src, os.fdopen(os.open(target, os.O_RDWR | os.O_CREAT, 0o644), "r+b") as dst:
        fcntl.ioctl(dst, 0x4020940D, struct.pack("=qQQQ", src.fileno(), offset, length, 0))
        os.fsync(dst.fileno())


def layout(path):
    data = bytearray(32 + 56 * 256)
    struct.pack_into("=QQIIII", data, 0, 0, (1 << 64) - 1, 1, 0, 256, 0)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as handle:
        fcntl.ioctl(handle, 0xC020660B, data, True)
    count = struct.unpack_from("=I", data, 20)[0]
    assert 0 < count <= 256, (path, count)
    return [struct.unpack_from("=QQQ16xI", data, 32 + 56 * index) for index in range(count)]


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def test(root, binary, memo, bun, timed_only, defrag):
    root.mkdir()
    home, state, source, target = (root / name for name in ("home", "state", "main", "linked"))
    home.mkdir()
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": os.defpath,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "LANG": "C"}

    def run(*args, enabled=False):
        job = subprocess.run(args, env=env | ({"STRATA_BUN_OUTPUTS": "1"} if enabled else {}),
                             check=True, capture_output=True, text=True, timeout=60)
        assert not job.stderr or args[0] == "git", (args, job.stderr)
        return job.stdout

    def git(*args):
        return run("git", "-C", source, "-c", "user.name=Fixture", "-c",
                   "user.email=fixture@example.invalid", *args)

    run("git", "init", "-qb", "main", source)
    (source / ".gitignore").write_text("node_modules/\n")
    payloads = {f"asset-{i}": bytes([i + 10]) * ASSET_BYTES for i in range(ASSETS)}
    if bun:
        bundle = root / "package.tgz"
        manifest = b'{"name":"memo-fixture","version":"1.0.0","main":"asset-0"}'
        with tarfile.open(bundle, "w:gz") as archive:
            for filename, content in (payloads | {"package.json": manifest}).items():
                entry = tarfile.TarInfo(f"package/{filename}")
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
        (source / "package.json").write_text(json.dumps({
            "name": "memo-project", "dependencies": {"memo-fixture": f"file:{bundle}"}
        }))
    git("add", ".")
    git("commit", "-qm", "Fixture")
    git("worktree", "add", "-q", "--detach", target)
    if bun:
        def install(directory, label):
            modules = directory / "node_modules"
            modules.mkdir()
            os.setxattr(modules, "btrfs.compression", b"zstd")
            subprocess.run(
                [bun, "install", "--offline", "--no-save", "--linker", "isolated",
                 "--ignore-scripts", "--registry", "http://127.0.0.1:9", "--backend=copyfile"],
                cwd=directory, env=env | {
                    "BUN_INSTALL_CACHE_DIR": str(root / f"cache-{label}"),
                    "BUN_NO_TELEMETRY": "1", "DO_NOT_TRACK": "1",
                }, check=True, capture_output=True, timeout=60,
            )
            asset, = (modules / ".bun").rglob("asset-0")
            return asset.parent

        src, dst = install(source, "source"), install(target, "target")
        assert src.relative_to(source) == dst.relative_to(target)
    else:
        src, dst = source / PACKAGE, target / PACKAGE
        src.mkdir(parents=True)
        dst.mkdir(parents=True)
    for name, data in payloads.items():
        if not bun:
            zstd(src / name, data)
            zstd(dst / name, data)
        src_map, dst_map = layout(src / name), layout(dst / name)
        assert all(extent[3] & ENCODED for extent in src_map + dst_map)
        assert src_map != dst_map
        assert (src / name).stat().st_nlink == (dst / name).stat().st_nlink == 1

    backing = root / "zstd-backing"
    front, back = b"A" * SLICE, b"B" * SLICE
    zstd(backing, front + back)
    assert len(layout(backing)) == 1
    for name, offset in (("edit", 0), ("collision", SLICE)):
        clone(backing, src / name, 0, SLICE)
        clone(backing, dst / name, offset, SLICE)
        assert layout(src / name) == layout(dst / name)
        assert all(extent[3] & (ENCODED | SHARED) == ENCODED | SHARED for extent in layout(src / name))
    plain = random.Random(71).randbytes(SIZE)
    write(src / "linear", plain)
    clone(src / "linear", dst / "linear", 0, SIZE)
    assert all(not extent[3] & ENCODED for extent in layout(src / "linear"))
    payloads |= {"edit": front, "collision": front, "linear": plain}

    run(binary, "register", source)
    run(binary, "maintain")
    database, = state.rglob("*-v4.sqlite3")

    def expire_sweep():
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE bun_cursor SET next_scan=0")

    def sweep():
        start_wall, start_cpu = time.monotonic(), cpu()
        result = json.loads(run(binary, "maintain", enabled=True))
        return result, {"wall_ms": 1000 * (time.monotonic() - start_wall),
                        "cpu_ms": 1000 * (cpu() - start_cpu)}

    def db_stats():
        with closing(sqlite3.connect(database)) as db:
            page_count, = db.execute("PRAGMA page_count").fetchone()
            free_pages, = db.execute("PRAGMA freelist_count").fetchone()
            rows = db.execute("SELECT count(*) FROM bun_verified_pairs").fetchone()[0] if memo else 0
        return {"bytes": database.stat().st_size, "pages": page_count, "free_pages": free_pages, "rows": rows}

    def phase():
        result, timing = sweep()
        assert not result["limited"], result
        report = result["bun_outputs"]
        return report | timing | {"sqlite": db_stats()}

    first = phase()
    total = ASSETS * ASSET_BYTES + SLICE
    assert first["bytes_accepted"] == total, first
    assert first["bytes_submitted"] == total + SLICE, first
    assert first["bytes_skipped_mapped_shared"] == SIZE, first
    assert all(layout(src / name) == layout(dst / name) for name in payloads)
    assert all(extent[3] & SHARED for name in payloads for extent in layout(dst / name))
    assert first.get("bytes_skipped_verified_pair", 0) == 0
    assert first["sqlite"]["rows"] == (ASSETS + 1 if memo else 0)

    expire_sweep()
    warm = phase()
    assert warm["bytes_skipped_mapped_shared"] == SIZE
    assert warm["bytes_submitted"] == (SLICE if memo else total + SLICE)
    assert warm["bytes_accepted"] == (0 if memo else total)
    assert warm["sqlite"] == first["sqlite"]
    if memo:
        assert warm["bytes_skipped_verified_pair"] == total and warm["ioctl_calls"] == 1
    if timed_only:
        return {"first": first, "warm": warm}

    defrag_result = {}
    if defrag:
        rewritten = dst / "asset-1"
        metadata = rewritten.stat()
        run("btrfs", "filesystem", "defragment", "-czstd", "-f", rewritten)
        assert layout(src / "asset-1") != layout(rewritten)
        assert rewritten.read_bytes() == payloads["asset-1"]
        ctime_unchanged = rewritten.stat().st_ctime_ns == metadata.st_ctime_ns
        expire_sweep()
        defrag_result = {"defrag": phase(), "defrag_ctime_unchanged": ctime_unchanged}
        if memo:
            assert defrag_result["defrag"]["bytes_accepted"] == ASSET_BYTES
            assert defrag_result["defrag"]["bytes_submitted"] == ASSET_BYTES + SLICE
            assert defrag_result["defrag"]["bytes_skipped_verified_pair"] == total - ASSET_BYTES
        assert layout(src / "asset-1") == layout(rewritten)

    # Deliberately preserve the inode, size, mtime, and all reported FIEMAP
    # tuples while replacing the decoded slice in the previously verified file.
    edited = dst / "edit"
    old = edited.stat()
    clone(backing, edited, SLICE, SLICE)
    os.utime(edited, ns=(old.st_atime_ns, old.st_mtime_ns))
    new = edited.stat()
    assert (old.st_ino, old.st_size, old.st_mtime_ns) == (new.st_ino, new.st_size, new.st_mtime_ns)
    assert old.st_ctime_ns != new.st_ctime_ns
    assert layout(src / "edit") == layout(edited)

    replaced = dst / "asset-0"
    old = replaced.stat()
    replacement = root / "new-install"
    zstd(replacement, payloads["asset-0"])
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(replaced)
    assert replaced.stat().st_ino != old.st_ino

    expire_sweep()
    changed = phase()
    assert changed["bytes_accepted"] == (ASSET_BYTES if memo else ASSETS * ASSET_BYTES)
    if memo:
        assert changed["bytes_skipped_verified_pair"] == (ASSETS - 1) * ASSET_BYTES
        assert changed["bytes_submitted"] == ASSET_BYTES + 2 * SLICE
        assert changed["ioctl_calls"] == 3
    assert layout(src / "asset-0") == layout(replaced)
    assert git("status", "--porcelain") == ""
    for name, data in payloads.items():
        assert (src / name).read_bytes() == data
        assert (dst / name).read_bytes() == (back if name in {"edit", "collision"} else data)

    if memo:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE bun_verified_pairs SET verified_at=0")
        expire_sweep()
        expired = phase()
        assert expired["bytes_skipped_verified_pair"] == 0
        assert expired["bytes_accepted"] == ASSETS * ASSET_BYTES
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM bun_verified_pairs")
            db.executemany("INSERT INTO bun_verified_pairs(slot,pair,verified_at) VALUES (?, ?, 0)",
                           [(index.to_bytes(32, "big"), bytes(32)) for index in range(MAX_VERIFIED)])
        expire_sweep()
        capped = phase()
        assert capped["sqlite"]["rows"] == MAX_VERIFIED
        return {"first": first, "warm": warm, **defrag_result, "changed": changed, "expired": expired, "capped": capped}
    return {"first": first, "warm": warm, **defrag_result, "changed": changed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--parent", type=Path, default=Path.cwd())
    parser.add_argument("--pairs", type=int, default=1)
    parser.add_argument("--bun", type=Path, help="Install the payload via local Bun copyfile backend.")
    parser.add_argument("--timed-only", action="store_true", help="Measure cold and warm sweeps only.")
    parser.add_argument("--defrag", action="store_true", help="Also exercise native Btrfs defragmentation.")
    args = parser.parse_args()
    bun = args.bun.resolve(strict=True) if args.bun else None
    results = []
    with tempfile.TemporaryDirectory(prefix="strata-bun-verified-", dir=args.parent.resolve()) as name:
        for index in range(args.pairs):
            arms = [("candidate", args.binary.resolve(strict=True), True)]
            if args.baseline:
                arms.insert(0, ("baseline", args.baseline.resolve(strict=True), False))
            for label, binary, memo in (arms if index % 2 == 0 else reversed(arms)):
                result = test(Path(name) / f"{index}-{label}", binary, memo, bun, args.timed_only, args.defrag)
                results.append({"pair": index + 1, "arm": label, **result})
    print(json.dumps({"kernel": os.uname().release, "installed_with_bun": bool(bun),
                      "cases": results}, indent=2))
