"""Qualify base metadata joined with an edited checkpoint on native Linux."""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parent
sys.path[:0] = [str(CHUNKS / name) for name in ("metadata", "upper-checkpoint")]
import capture
from mount_replay import mount_lower, telemetry


def read_json(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")


def metadata(path):
    info = path.stat()
    return stat.S_IMODE(info.st_mode), info.st_mtime_ns


def allocation(path):
    info = path.stat()
    return dict(logical_bytes=info.st_size, allocated_bytes=info.st_blocks * 512)


def base_capture(inventory, archive, root):
    started = time.monotonic()
    dirs, files, coverage = capture.capture(inventory, verify_content=True)
    assert coverage["wanted_files"] == coverage["captured_files"] and files
    assert coverage["wanted_directories"] == coverage["captured_directories"] and dirs
    assert not coverage["rejected_file_paths"]
    archive_hash = capture.bind_archive(archive, inventory)
    sidecar = root / "base.side"
    capture.emit(sidecar, archive_hash, dirs, files)
    assert sidecar.stat().st_size == capture.HEADER.size + capture.RECORD.size * (len(dirs) + len(files)) + 32
    with archive.open("rb") as source:
        source.seek(-8, os.SEEK_END)
        archive_format = source.read(8).decode("ascii")
    coverage.update(elapsed_s=time.monotonic() - started, archive_format=archive_format, **allocation(sidecar))
    write_json(root / "base-oracle.json", dict(dirs=dirs, files=files))
    return coverage, archive_hash.hex()


def assert_meta(path, expected, *, is_file):
    info = path.stat()
    assert (stat.S_ISREG if is_file else stat.S_ISDIR)(info.st_mode)
    assert metadata(path) == tuple(expected), (path, metadata(path), expected)
    assert (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid())
    return info


def staged_changes(bench, root, groups, small, base_meta):
    staging = root / "staging"
    staging.mkdir()
    manifest, edits = [], {}
    if small:
        groups = groups[:1]
        picked = list(sorted(groups[0]["files"]))[0]
        spec = groups[0]["files"][picked]
        choices = [(0, picked, spec, Path(groups[0]["root"]) / picked)]
    else:
        rows, _, donors, _, _ = bench["selection"](groups)
        choices = [row for row in rows if row[:2] in donors]
    for ordinal, (index, relative, spec, source) in enumerate(choices):
        tail = Path(relative).relative_to("target")
        file = staging / f"upper-{index:02}" / tail
        file.parent.mkdir(parents=True, exist_ok=True)
        with bench["read_input"](source) as original, file.open("xb") as target:
            shutil.copyfileobj(original, target, 1 << 20)
        assert digest(file) == spec["sha256"]
        if small:
            with file.open("ab") as stream:
                stream.write(b"edited metadata regression")
        key = f"tree-{index:02}/{relative}"
        old_mode, old_mtime = base_meta[key]
        mode = 0o640 if old_mode != 0o640 else 0o750
        mtime = 1_735_460_000_555_444_333 + ordinal
        if old_mtime == mtime:
            mtime += len(choices)
        file.chmod(mode)
        os.utime(file, ns=(mtime, mtime))
        assert_meta(file, (mode, mtime), is_file=True)
        original = groups[index]["files"][relative]
        after = digest(file)
        size = file.stat().st_size
        assert after != original["sha256"]
        manifest.append(dict(path=key, before=original["sha256"], bytes=original["bytes"],
                             after=after, after_bytes=size))
        edits[key] = dict(sha256=after, bytes=size, mode=mode, mtime_ns=mtime)
    write_json(root / "changes.json", manifest)
    return staging, edits


def pack(binary, command, archive, staging, root, name):
    sidecar = root / name
    out = subprocess.check_output(
        [binary, command, archive, staging, root / "changes.json", sidecar], text=True, timeout=300
    )
    return sidecar, json.loads(out) | allocation(sidecar) | dict(sha256=digest(sidecar))


def check_xattrs(path):
    assert os.listxattr(path) == []
    try:
        os.getxattr(path, "user.absent")
    except OSError as error:
        assert error.errno == errno.ENODATA
    else:
        raise AssertionError("unexpected xattr")


def verify_mount(capacity, binary, archive, root, checkpoint, dirs, files, groups, edits, combined):
    lower = root / "lower"
    lower.mkdir(exist_ok=True)
    socket = root / "metrics.sock"
    socket.unlink(missing_ok=True)
    originals = {f"tree-{i:02}/{relative}": spec for i, group in enumerate(groups)
                 for relative, spec in group["files"].items()}
    edited = {name: (row["mode"], row["mtime_ns"]) for name, row in edits.items()}
    exports = originals | edits
    extra = ("--base-metadata", root / "base.side") if combined else ()
    expected_files = files | edited if combined else dict.fromkeys(files, (0o644, 0))
    expected_dirs = dirs if combined else dict.fromkeys(dirs, (0o755, 0))
    with mount_lower(capacity, binary, archive, checkpoint, lower, socket, extra_args=extra) as ready:
        started = time.monotonic()
        mountinfo = next(line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                         if line.split()[4] == str(lower))
        flags = set(mountinfo.split()[5].split(","))
        assert {"ro", "noexec", "nosuid", "nodev", "noatime"}.issubset(flags), flags
        assert_meta(lower, (0o755, 0), is_file=False)
        for name, row in expected_dirs.items():
            assert_meta(lower / name, row, is_file=False)
        for name, row in exports.items():
            path = lower / name
            expected = expected_files[name]
            info = assert_meta(path, expected, is_file=True)
            assert info.st_size == row["bytes"]
            assert info.st_atime_ns == 0 and info.st_ctime_ns == 0
            assert digest(path) == row["sha256"]
            if combined and name in edited:
                check_xattrs(path)
        assert {p.relative_to(lower).as_posix() for p in lower.rglob("*") if p.is_file()} == set(files)
        assert {p.relative_to(lower).as_posix() for p in lower.rglob("*") if p.is_dir()} == set(dirs)
        direct = time.monotonic() - started
        store = root / "worktrees"
        store.mkdir(exist_ok=True)
        layers = store / "layers"
        if not layers.exists():
            layers.mkdir()
            trees = capacity.make_trees(store, groups)
        else:
            trees = [store / f"tree-{i:02}" for i in range(len(groups))]
        with capacity.connect(layers, trees, lower):
            started = time.monotonic()
            checked = 0
            for name, row in expected_files.items():
                tree, relative = name.split("/", 1)
                merged = store / tree / relative
                info = assert_meta(merged, row, is_file=True)
                assert info.st_size == exports[name]["bytes"]
                assert digest(merged) == exports[name]["sha256"]
                checked += 1
            nested_dirs = {name: row for name, row in expected_dirs.items() if len(Path(name).parts) > 2}
            for name, row in nested_dirs.items():
                assert_meta(store / name, row, is_file=False)
            for path in trees:
                assert capacity.command("git", "-C", path, "status", "--porcelain=v1") == ""
            merged_time = time.monotonic() - started
            stats = telemetry(socket)
            assert stats["decode_errors"] == 0
        assert not any(p.is_file() for p in layers.glob("upper-*/**/*"))
        assert all(not os.path.ismount(tree / "target") for tree in trees)
    assert not os.path.ismount(lower)
    return dict(fuse_ready_ms=ready, direct_verify_s=direct, overlay_verify_s=merged_time,
                overlay_trees=len(trees), content_hashes_verified=len(files),
                direct_base_files_verified=len(files) - len(edits) if combined else 0,
                direct_base_dirs_verified=len(dirs) if combined else 0, overlay_files_and_hashes_verified=checked,
                overlay_nested_dirs_verified=len(nested_dirs), edit_rows_verified=len(edits),
                edited_mode_and_mtime_overrode_base=combined, empty_uppers=True,
                direct_mount_flags=sorted(flags), clean_unmount=True, telemetry=stats)


def reject(binary, archive, checkpoint, legacy, root):
    payload = (root / "base.side").read_bytes()
    checks = []
    for label, offset, mask, expected in (
        ("base_checksum", 24, 8, "checksum"),
        ("base_archive_digest", 24, 8, "hash mismatch"),
        ("base_owner", 16, 128, "owner"),
        ("base_directory_count", 8, 128, "counts"),
        ("base_file_count", 12, 128, "counts"),
        ("base_mode_bits", capture.HEADER.size + 1, 64, "invalid metadata row"),
    ):
        corrupt = bytearray(payload[:-32])
        corrupt[offset] ^= mask
        checksum = payload[-32:] if label == "base_checksum" else hashlib.sha256(corrupt).digest()
        bad = root / f"{label}.side"
        bad.write_bytes(corrupt + checksum)
        checks.append((label, checkpoint, bad, expected))
    wrong_partition = bytearray(payload[:-32])
    directories, files = struct.unpack_from("<II", wrong_partition, 8)
    struct.pack_into("<II", wrong_partition, 8, directories - 1, files + 1)
    wrong_path = root / "wrong-partition.side"
    wrong_path.write_bytes(wrong_partition + hashlib.sha256(wrong_partition).digest())
    checks.append(("base_wrong_directory_file_partition", checkpoint, wrong_path, "too few entries"))
    checks.append(("legacy_checkpoint_with_base_metadata", legacy, root / "base.side",
                   "requires captured metadata for every checkpoint edit"))
    controls = {}
    for label, checkpoint, bad, expected in checks:
        target = root / "invalid"
        target.mkdir(exist_ok=True)
        endpoint = root / "invalid.sock"
        outcome = subprocess.run([binary, archive, checkpoint, target, endpoint, "--no-open",
                                  "--base-metadata", bad], capture_output=True, text=True, timeout=15)
        assert outcome.returncode != 0 and expected in outcome.stderr, outcome.stderr
        assert not os.path.ismount(target) and not endpoint.exists()
        controls[label] = dict(exit_code=outcome.returncode, diagnostic=outcome.stderr.strip())
    return controls


def measured_capacity(capacity, archive, root, checkpoint):
    store = root / "capacity"
    store.mkdir()
    shutil.copyfile(archive, store / "archive")
    os.link(checkpoint, store / "checkpoint")
    without = capacity.capacity(store, root)
    os.link(root / "base.side", store / "base.side")
    with_base = capacity.capacity(store, root)
    return dict(without_base_metadata=without, with_base_metadata=with_base,
                delta={key: with_base[key] - without[key] for key in without},
                method="matched mkfs.btrfs rootdir images, zstd:3, DATA single, METADATA and SYSTEM DUP")


def inside(root, archive, inventory, scope, binary, tool):
    bench = runpy.run_path(str(CHUNKS / "recorded-resizes" / "compare.py"))
    capacity = bench["capacity"]
    capacity.command("mount", "--make-rprivate", "/")
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    assert (os.geteuid(), os.getegid()) == (0, 0)
    groups = read_json(inventory)["groups"]
    expected = read_json(root / "base-oracle.json")
    dirs, files = expected["dirs"], expected["files"]
    staging, edits = staged_changes(bench, root, groups, scope == "small", files)
    modern, modern_pack = pack(tool, "pack-metadata", archive, staging, root, "modern.side")
    # V3 only accepts ordinary 0644 inputs and encodes no permissions or timestamps.
    for file in staging.glob("upper-*/**/*"):
        if file.is_file():
            file.chmod(0o644)
    legacy, legacy_pack = pack(tool, "pack", archive, staging, root, "legacy.side")
    assert modern_pack["sidecar_version"] == (4 if scope == "small" else 5)
    assert legacy_pack["sidecar_version"] == (2 if scope == "small" else 3)
    assert len(edits) == (1 if scope == "small" else 155)
    if scope == "full":
        assert modern_pack["peer_files"] == len(edits)
        assert modern_pack["logical_bytes"] - legacy_pack["logical_bytes"] == 18 * len(edits)
    report = dict(modern_pack=modern_pack, legacy_pack=legacy_pack, mounts={})
    for label, checkpoint, has_metadata in (("fresh", modern, True), ("reopened", modern, True),
                                            ("legacy_without_base_metadata", legacy, False)):
        report["mounts"][label] = verify_mount(capacity, binary, archive, root, checkpoint,
                                               dirs, files, groups, edits, has_metadata)
    report["invalid_base_inputs"] = reject(binary, archive, modern, legacy, root)
    report["capacity"] = measured_capacity(capacity, archive, root, modern) if scope == "full" else None
    assert digest(modern) == modern_pack["sha256"] and digest(legacy) == legacy_pack["sha256"]
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inventory", "archive", "packer", "tool", "binary", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    for name, value in vars(args).items():
        setattr(args, name, value.resolve())
    if args.output.exists():
        parser.error("choose a new output")
    parity = runpy.run_path(str(CHUNKS / "metadata" / "parity.py"))
    source = read_json(args.inventory)
    assert len(source["groups"]) == 12 and sum(len(g["files"]) for g in source["groups"]) == 1480
    report = dict(kernel=os.uname().release, runner_sha256=digest(Path(__file__)),
                  inventory_sha256=digest(args.inventory), binary_sha256=digest(args.binary),
                  tool_sha256=digest(args.tool), packer_sha256=digest(args.packer),
                  base_capture_sha256=digest(Path(capture.__file__)), lab_runs={})
    report["scratch_filesystem"] = subprocess.check_output(
        ["findmnt", "-nT", args.scratch, "-o", "FSTYPE"], text=True, timeout=5).strip()
    for scope in ("small", "full"):
        with tempfile.TemporaryDirectory(prefix="joined-md-", dir=args.scratch) as temp:
            root = Path(temp)
            if scope == "small":
                fixture, archive, _ = parity["case"](root, args.packer, args.inventory)
                inventory = root / "fixture.json"
                write_json(inventory, fixture)
            else:
                fixture, inventory, archive = source, args.inventory, args.archive
            coverage, original_sha = base_capture(fixture, archive, root)
            sidecar = root / "base.side"
            sidecar_sha = digest(sidecar)
            print(f"{scope} base captured and verified; starting native mount trials", file=sys.stderr, flush=True)
            out = subprocess.check_output(
                ["unshare", "-Urnm", "--", sys.executable, "-B", __file__, "--inside",
                 root, archive, inventory, scope, args.binary, args.tool], text=True, timeout=900
            )
            assert digest(archive) == original_sha and digest(sidecar) == sidecar_sha
            report["lab_runs"][scope] = json.loads(out) | dict(
                base_capture=coverage, archive_sha256=original_sha, archive_unchanged=True,
                base_sidecar_sha256=sidecar_sha, base_sidecar_unchanged=True)
        assert not Path(temp).exists()
        report["lab_runs"][scope]["scratch_removed"] = True
    assert digest(args.inventory) == report["inventory_sha256"]
    write_json(args.output, report)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--inside":
        root, archive, inventory, scope, binary, tool = sys.argv[2:]
        inside(Path(root), Path(archive), Path(inventory), scope, Path(binary), Path(tool))
    else:
        main()
