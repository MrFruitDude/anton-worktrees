"""Compare aligned reachable bases and native Git storage for sibling revisions."""

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch
import zlib

HERE = Path(__file__).resolve().parent
if sys.argv[1:] not in (["--guest"], ["--trial"]):
    sys.path[:0] = [str(HERE.parent), str(HERE.parents[2])]
import capacity as cap
import device_io as device
from background_device_io import pilot_control

ROOT = Path("/fixture")
NAME = "asset.bin"
POSITIONS = (39, 347, 811)
ARMS = ("stock", "ordinary-share", "aligned-share")
ORDERS = (ARMS, ARMS[::-1])


def git(repo, env, *args, stdin=None, input=None, stdout=subprocess.PIPE):
    if stdin is None and input is None:
        stdin = subprocess.DEVNULL
    return cap.command(["/usr/bin/git", "-C", repo, *args], env,
                       stdout=stdout, stdin=stdin, input=input)


def varint(size):
    result = bytearray()
    while size >= 128:
        result.append((size & 127) | 128)
        size >>= 7
    result.append(size)
    return bytes(result)


def object_header(kind, size):
    head = bytes([(kind << 4) | (size & 15) | (128 if size >= 16 else 0)])
    return head + (varint(size >> 4) if size >= 16 else b"")


def copy_instruction(offset, length):
    assert 0 < length < 1 << 24
    mask, data = 128, bytearray()
    values = [*offset.to_bytes(4, "little"), *length.to_bytes(3, "little")]
    for index, byte in enumerate(values):
        if byte:
            mask |= 1 << index
            data.append(byte)
    return bytes([mask]) + data


def reference_delta(base_oid, blob, page):
    pos = page * cap.PAGE
    end = pos + cap.PAGE
    delta = bytearray(varint(cap.SIZE) * 2)
    delta.extend(copy_instruction(0, pos))
    for start in range(pos, end, 127):
        chunk = blob[start:min(start + 127, end)]
        delta.extend(bytes([len(chunk)]) + chunk)
    delta.extend(copy_instruction(end, cap.SIZE - end))
    return object_header(7, len(delta)) + bytes.fromhex(base_oid) + zlib.compress(delta, 9)


def native_pack(repo, env, path, oids=None):
    args = ("--all",) if oids is None else ()
    payload = None if oids is None else ("\n".join(sorted(oids)) + "\n").encode()
    with path.open("wb") as output:
        git(repo, env, "pack-objects", "--stdout", *args, input=payload, stdout=output)


def pack_rows(repo, env, index):
    rows = {}
    for line in git(repo, env, "verify-pack", "-v", index).decode().splitlines():
        fields = line.split()
        if len(fields) >= 5 and len(fields[0]) == 40:
            rows[fields[0]] = dict(kind=fields[1], packed_bytes=int(fields[3]),
                                   delta_parent=fields[6] if len(fields) == 7 else None)
    return rows


def fixture(repo, env, pair):
    repo.mkdir()
    git(repo, env, "init", "-qb", "main", "--object-format=sha1")
    git(repo, env, "config", "gc.auto", "0")
    source = repo / NAME
    base = random.Random(pair + 83).randbytes(cap.SIZE)
    source.write_bytes(base)
    git(repo, env, "add", ".")
    git(repo, env, "commit", "-qm", "Reachable asset base")
    base_commit = git(repo, env, "rev-parse", "HEAD").decode().strip()
    variants = []
    for n, page in enumerate(POSITIONS):
        branch = f"revision-{n}"
        git(repo, env, "switch", "-qc", branch, "main")
        start = page * cap.PAGE
        blob = base[:start] + random.Random(pair * 10 + n + 107).randbytes(cap.PAGE) + base[start+cap.PAGE:]
        source.write_bytes(blob)
        git(repo, env, "commit", "-qam", branch)
        assert git(repo, env, "rev-parse", "HEAD^").decode().strip() == base_commit
        oid = git(repo, env, "rev-parse", f"HEAD:{NAME}").decode().strip()
        expect = hashlib.sha256(blob).hexdigest()
        variants.append(dict(branch=branch, oid=oid, page=page, sha256=expect, blob=blob))
    git(repo, env, "switch", "-q", "main")
    assert source.read_bytes() == base
    base_oid = git(repo, env, "rev-parse", f"HEAD:{NAME}").decode().strip()
    objects = {line.split(" ", 1)[0] for line in git(repo, env, "rev-list", "--objects", "--all").decode().splitlines()}
    assert len(objects) == 12
    return base_oid, variants, objects


def aligned_packs(root, repo, env, base, variants, objects):
    manifest = root / "manifest.tsv"
    manifest.write_text(f"{base}\t{repo / NAME}\n")
    pending = root / "aligned.pack"
    rows = cap.command(["/usr/bin/strata-worktrees", pending, manifest], env, stdout=subprocess.PIPE)
    spans = cap.validate_spans(rows, {base: repo / NAME}, pending)
    assert sum(row[3] for row in spans) == cap.SIZE
    raw = pending.read_bytes()
    assert raw[:12] == b"PACK" + struct.pack(">II", 2, 1)
    assert hashlib.sha1(raw[:-20]).digest() == raw[-20:]
    with pending.open("r+b") as pack:
        pack.seek(8)
        pack.write(struct.pack(">I", 1 + len(variants)))
        pack.seek(-20, os.SEEK_END)
        for row in variants:
            pack.write(reference_delta(base, row["blob"], row["page"]))
        pack.flush()
        pack.seek(0)
        trailer = hashlib.file_digest(pack, "sha1").digest()
        pack.seek(0, os.SEEK_END)
        pack.write(trailer)
    manifest.unlink()
    ordinary = root / "metadata.pack"
    native_pack(repo, env, ordinary, objects - {base, *(row["oid"] for row in variants)})
    return [pending, ordinary], spans


def install(repo, env, files, expected_objects):
    installed, objects = [], {}
    for path in files:
        with path.open("rb") as source:
            name = git(repo, env, "index-pack", "--strict", "--stdin", stdin=source).decode().split()[-1]
        pack = repo / ".git/objects/pack" / f"pack-{name}.pack"
        assert cap.sha(pack) == cap.sha(path)
        path.unlink()
        rows = pack_rows(repo, env, pack.with_suffix(".idx"))
        assert not objects.keys() & rows.keys()
        objects.update(rows)
        installed.append(pack)
    assert set(objects) == expected_objects
    git(repo, env, "prune-packed")
    assert not any(path.is_file() for path in (repo / ".git/objects").glob("[a-f0-9][a-f0-9]/*"))
    assert git(repo, env, "fsck", "--full") == b""
    return installed, objects


def shared_checkout(base, dest, variant):
    before = dest.stat()
    offset = variant["page"] * cap.PAGE
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as output, base.open("rb") as donor:
        stage = Path(output.name)
        try:
            fcntl.ioctl(output, 0x40049409, donor.fileno())  # FICLONE
            output.seek(offset)
            output.write(variant["blob"][offset:offset + cap.PAGE])
            output.flush()
            os.fchmod(output.fileno(), stat.S_IMODE(before.st_mode))
            os.utime(stage, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert cap.sha(stage) == variant["sha256"]
            stage.replace(dest)
        finally:
            stage.unlink(missing_ok=True)


def sample():
    return device.linux_stats(Path("/sys/block/vdb/stat").read_text())


def trial(pair, arm):
    root = ROOT / "run"
    root.mkdir()
    subprocess.run(["/usr/bin/chattr", "+m", root], check=True)
    env = dict(HOME=str(root / "home"), PATH="/usr/bin:/bin", LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_OPTIONAL_LOCKS="0", GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="test@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="test@example.invalid",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    Path(env["HOME"]).mkdir()
    counter = pilot_control(sample)
    volumes = {"empty": cap.allocation(root)}
    phases = {}

    def phase(name, work):
        before = sample()
        start = time.monotonic_ns()
        result = work()
        end = time.monotonic_ns()
        cap.flush(root)
        phases[name] = dict(command_ns=end-start, through_flush_ns=time.monotonic_ns()-start,
                            block_io=device.delta(before, sample()))
        return result

    repo = root / "repo"
    base, variants, expected_objects = phase("prepare", lambda: fixture(repo, env, pair))

    def packed():
        if arm == "aligned-share":
            return aligned_packs(root, repo, env, base, variants, expected_objects)
        path = root / "native.pack"
        native_pack(repo, env, path)
        return [path], []

    files, spans = phase("generate_packs", packed)
    packs, objects = phase("install_packs", lambda: install(repo, env, files, expected_objects))
    asset_oids = {base, *(r["oid"] for r in variants)}
    assert sum(row["delta_parent"] is not None for oid, row in objects.items() if oid in asset_oids) == 3
    if spans:
        assert objects[base]["delta_parent"] is None
        assert all(objects[row["oid"]]["delta_parent"] == base for row in variants)
    paths = [root / row["branch"] for row in variants]

    def checkout():
        for location, row in zip(paths, variants):
            git(repo, env, "worktree", "add", "-q", location, row["branch"])

    phase("native_checkouts", checkout)
    volumes["before_sharing"] = cap.allocation(root)
    base_path = repo / NAME
    base_sha = cap.sha(base_path)
    for path, row in zip(paths, variants):
        assert cap.sha(path / NAME) == row["sha256"]

    def share_base():
        for _, pos, offset, length in spans:
            cap.dedupe(packs[0], pos, length, [(base_path, offset)])

    def share_branches():
        for path, row in zip(paths, variants):
            shared_checkout(base_path, path / NAME, row)

    if spans:
        phase("share_pack_to_base", share_base)
    if arm != "stock":
        phase("share_equal_pages_to_revisions", share_branches)
    volumes["after_sharing"] = cap.allocation(root)
    for path, row in zip(paths, variants):
        assert cap.sha(path / NAME) == row["sha256"]
        assert git(path, env, "status", "--porcelain=v1") == b""
    assert git(repo, env, "status", "--porcelain=v1") == b""
    mapping = cap.maps(base_path)
    changed = []
    eligible = 0
    for path, row in zip(paths, variants):
        target = cap.maps(path / NAME)
        pos = row["page"] * cap.PAGE
        local = cap.mapped_pieces(target, pos, cap.PAGE)
        assert cap.overlap(cap.intervals(mapping), local) == 0
        assert all(cap.overlap(other, local) == 0 for other in changed)
        changed.append(local)
        for start, size in ((0, pos), (pos + cap.PAGE, cap.SIZE - pos - cap.PAGE)):
            first = cap.mapped_pieces(mapping, start, size)
            second = cap.mapped_pieces(target, start, size)
            assert (first == second) == (arm != "stock")
            if first == second:
                eligible += size
    for _, pos, offset, length in spans:
        assert cap.mapped_pieces(cap.maps(packs[0]), pos, length) == cap.mapped_pieces(mapping, offset, length)

    installed_files = [p for pack in packs for p in (pack, pack.with_suffix(".idx"))]
    immutables = {p.name: cap.sha(p) for p in installed_files}
    with (paths[-1] / NAME).open("r+b") as edited:
        first = edited.read(1)
        edited.seek(0)
        edited.write(bytes([first[0] ^ 1]))
        edited.flush()
        os.fsync(edited.fileno())
    assert git(paths[-1], env, "status", "--porcelain=v1") == b" M asset.bin\n"
    assert cap.sha(base_path) == base_sha
    assert all(cap.sha(path / NAME) == row["sha256"] for path, row in zip(paths[:-1], variants))
    assert immutables == {p.name: cap.sha(p) for p in installed_files}
    assert git(repo, env, "fsck", "--full") == b""
    return dict(pair=pair, arm=arm, volumes=volumes, phases=phases, counter_control=counter,
                base_oid=base, source_sha256=base_sha, sibling_sha256=[r["sha256"] for r in variants],
                sibling_oids=[r["oid"] for r in variants], changed_pages=POSITIONS,
                overlap_equal_worktree_bytes=eligible, aligned_base_bytes=sum(row[3] for row in spans),
                packs=[dict(pack_bytes=p.stat().st_size, index_bytes=p.with_suffix(".idx").stat().st_size)
                       for p in packs], packed_objects=objects, installed_sha256=immutables,
                git_fsck_no_dangling=True, local_changed_pages_verified=True, edit_isolated=True)


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        for name, path, fs in ((b"proc", b"/proc", b"proc"), (b"sysfs", b"/sys", b"sysfs"),
                               (b"devtmpfs", b"/dev", b"devtmpfs"), (b"/dev/vdb", b"/fixture", b"btrfs")):
            if path == b"/dev" and Path("/dev/vdb").exists():
                continue
            if libc.mount(name, path, fs, 1024 if path == b"/fixture" else 0, None):
                raise OSError(ctypes.get_errno(), path.decode())
        os.chown(ROOT, 1000, 1000)
        child = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000, group=1000,
                                        extra_groups=[], text=True)
        print("STRATARESULT " + child.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qemu", "bios-dir", "kernel", "producer", "parent", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    args.binary, args.git = args.producer, Path("/usr/bin/git")
    args.files, args.bytes, args.worktrees, args.pairs = 1, cap.SIZE, len(POSITIONS), len(ORDERS)
    args.seed, args.idle, args.source_sha256 = None, None, None
    original = device.create_disk
    metadata = device.metadata

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            import background_device_io
            for script in (__file__, cap.__file__, background_device_io.__file__):
                shutil.copy2(script, root / "bench")
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/revisions.py --guest\n")
        original(path, size, *mkfs)

    def describe(args, _):
        row = metadata(args, "Fresh isolated Btrfs vdb per trial; syncfs before device and allocation sampling")
        return row | dict(status="RUNNING", orders=ORDERS)

    def verify(result):
        for pair, order in enumerate(ORDERS):
            arms = [r for r in result["runs"] if r["pair"] == pair]
            assert [r["arm"] for r in arms] == list(order)
            for key in ("base_oid", "source_sha256", "sibling_sha256", "sibling_oids"):
                assert all(r[key] == arms[0][key] for r in arms)
            assert all(set(r["packed_objects"]) == set(arms[0]["packed_objects"]) for r in arms)
            assert all(r["volumes"]["empty"] == arms[0]["volumes"]["empty"] for r in arms)
        result["status"] = "COMPLETE"
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage), patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(i, arm) for i, order in enumerate(ORDERS) for arm in order]),
          patch.object(device, "validate", verify)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        config = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split() if "=" in item)
        print(json.dumps(trial(int(config["strata_pair"]), config["strata_arm"])))
    else:
        main()
