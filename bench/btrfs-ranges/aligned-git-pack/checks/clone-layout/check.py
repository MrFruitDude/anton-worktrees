"""Check direct Btrfs cloning, standard Git pack parity, and inode isolation."""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import traceback
from unittest.mock import patch

if sys.argv[1:] not in (["--guest"], ["--trial"]):
    parents = Path(__file__).resolve().parents
    sys.path[:0] = [str(parents[2]), str(parents[4])]
import capacity as cap

PAGE = cap.PAGE
ROOT = Path("/fixture")


def run(*args, stdin=subprocess.DEVNULL, success=True):
    proc = subprocess.run(args, stdin=stdin, capture_output=True)
    assert (proc.returncode == 0) == success, proc.stderr.decode(errors="replace")
    return proc.stdout


def stamps(paths):
    return [(st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode, st.st_size,
             st.st_mtime_ns, st.st_ctime_ns) for st in (p.stat() for p in paths)]


def layout(writer, reference, inputs, output):
    files = [inputs / f"asset-{i}.bin" for i in range(2)]
    for i, path in enumerate(files):
        path.write_bytes(random.Random(i + 41).randbytes((4 << 20) + i * 113))
    repo = output / "git"
    run("git", "init", "--bare", "-q", "--object-format=sha1", repo)
    oids = [run("git", "-C", repo, "hash-object", path).decode().strip() for path in files]
    expected = {oid: cap.sha(path) for oid, path in zip(oids, files)}
    manifest = output / "manifest"
    manifest.write_text("".join(f"{oid}\t{path}\n" for oid, path in zip(oids, files)))
    cap.flush(output)
    before = stamps(files)
    source_maps = {oid: cap.maps(path) for oid, path in zip(oids, files)}
    results = {}

    for mode in ("plain", "delta"):
        flags = ("--delta-base",) if mode == "delta" else ()
        expected_pack = output / f"{mode}-ordinary.pack"
        clone_pack = output / f"{mode}-clone.pack"
        original = run(writer, "--bind-map", *flags, expected_pack, manifest)
        mapped = run(writer, "--bind-map", "--clone-layout", *flags, clone_pack, manifest)
        assert original == mapped and cap.sha(expected_pack) == cap.sha(clone_pack)
        reference_pack = output / f"{mode}-reference.pack"
        assert run(reference, "--bind-map", *flags, reference_pack, manifest) == mapped
        assert cap.sha(reference_pack) == cap.sha(clone_pack)
        cap.flush(output)
        pack_map = cap.maps(clone_pack)
        spans = []
        for line in mapped.decode().splitlines()[1:]:
            oid, start, work, size = line.split("\t")
            start, work, size = map(int, (start, work, size))
            assert cap.mapped_pieces(pack_map, start, size) == cap.mapped_pieces(
                source_maps[oid], work, size
            )
            spans.append((start, start + size))
        frames = {}
        image = clone_pack.read_bytes()
        for pos in range(0, len(image) - PAGE + 1, PAGE):
            if not any(start <= pos < end for start, end in spans):
                frames.setdefault(image[pos:pos + PAGE], []).append(pos)
        repeated = [group for group in frames.values() if len(group) > 1]
        shared = [group for group in repeated if len({
            tuple(cap.mapped_pieces(pack_map, pos, PAGE)) for pos in group
        }) == 1]
        assert shared and len(shared[0]) > 40
        with clone_pack.open("rb") as stream:
            name = run("git", "-C", repo, "index-pack", "--strict", "--stdin",
                       stdin=stream).decode().split()[-1]
        index = repo / "objects/pack" / f"pack-{name}.idx"
        objects = [line.split() for line in run("git", "-C", repo, "verify-pack", "-v", index).decode().splitlines()
                   if len(line.split()) > 4 and line.split()[1] == "blob"]
        assert len(objects) == (2 if mode == "plain" else 4)
        assert {line[0] for line in objects} >= set(oids)
        assert sum(len(line) == 7 for line in objects) == (0 if mode == "plain" else 2)
        run("git", "-C", repo, "fsck", "--full")
        results[mode] = dict(
            pack_sha256=cap.sha(clone_pack), pack_bytes=len(image), mapped_spans=len(spans),
            mapped_payload_bytes=sum(end-start for start, end in spans),
            repeated_frame_pages=sum(len(group) for group in shared), strict_git_objects=len(objects),
        )
        assert stamps(files) == before
        assert {oid: cap.maps(path) for oid, path in zip(oids, files)} == source_maps
        assert not run(writer, "--clone-layout", clone_pack, manifest, success=False)
        assert cap.sha(clone_pack) == results[mode]["pack_sha256"]

    for path in files:
        with path.open("r+b") as edit:
            edit.write(b"changed native source")
    rollback = output / "bad.pack"
    assert not run(writer, "--clone-layout", rollback, manifest, success=False)
    assert not rollback.exists()
    for mode, row in results.items():
        assert cap.sha(output / f"{mode}-clone.pack") == row["pack_sha256"]
    for oid in oids:
        blob = run("git", "-C", repo, "cat-file", "blob", oid)
        assert hashlib.sha256(blob).hexdigest() == expected[oid]
    return dict(modes=results, source_extent_counts=[len(source_maps[oid]) for oid in oids],
                source_layout_and_metadata_unchanged=True, source_mutation_isolated=True,
                mismatch_and_no_clobber_verified=True)


def guest():
    assert os.getpid() == 1 and Path("/strata-bench-vm").is_file()
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        for dev, path, fs in ((b"proc", b"/proc", b"proc"), (b"sysfs", b"/sys", b"sysfs"),
                              (b"devtmpfs", b"/dev", b"devtmpfs"), (b"/dev/vdb", b"/fixture", b"btrfs")):
            if path == b"/dev" and Path("/dev/vdb").exists():
                continue
            if libc.mount(dev, path, fs, 1024 if path == b"/fixture" else 0, None):
                raise OSError(ctypes.get_errno(), path.decode())
        run("/usr/bin/btrfs", "subvolume", "create", ROOT / "asset-subvolume")
        for path in (ROOT, ROOT / "asset-subvolume"):
            run("chattr", "+m", path)
            os.chown(path, 1000, 1000)
        child = subprocess.check_output([sys.executable, __file__, "--trial"], user=1000,
                                        group=1000, extra_groups=[], text=True)
        print("STRATARESULT " + child.strip(), flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        libc.reboot(0x4321fedc)


def trial():
    writer = "/usr/bin/strata-worktrees"
    reference = "/usr/bin/reference-aligned-pack"
    same = ROOT / "same"
    other = ROOT / "other"
    subvolume = ROOT / "asset-subvolume"
    assert subvolume.stat().st_ino == 256
    same.mkdir()
    other.mkdir()
    return dict(pair=0, arm="clone-layout", local=layout(writer, reference, same, same),
                cross_subvolume=layout(writer, reference, subvolume, other), subvolume_inode=256)


def main():
    import device_io as device
    parser = argparse.ArgumentParser(description=__doc__)
    for opt in ("qemu", "bios-dir", "kernel", "writer", "reference", "parent", "output"):
        parser.add_argument("--" + opt, type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    args.binary, args.git = args.writer, Path("/usr/bin/git")
    args.files, args.bytes, args.worktrees, args.pairs = 2, None, None, 1
    args.seed, args.idle, args.source_sha256 = None, None, None
    make_disk = device.create_disk
    metadata = device.metadata

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            shutil.copy2(__file__, root / "bench/clone-check.py")
            shutil.copy2(cap.__file__, root / "bench")
            device.stage_binary(root, args.reference, "/usr/bin/reference-aligned-pack")
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/clone-check.py --guest\n")
        make_disk(path, size, *mkfs)

    def describe(args, _):
        result = metadata(args, "Native Btrfs FIEMAP in a disposable networkless guest")
        result["scope"] = "Git pack bytes, reflink mappings, source metadata and integrity"
        result["reference_binary_sha256"] = cap.sha(args.reference)
        return result

    def verify(result):
        one, = result["runs"]
        assert one["subvolume_inode"] == 256
        # The two source layouts use the same data but different native extents.
        assert one["local"]["modes"] == one["cross_subvolume"]["modes"]
        with tempfile.TemporaryDirectory(dir=args.parent) as scratch:
            target = Path(scratch) / "pack"
            manifest = Path(scratch) / "manifest"
            manifest.touch()
            assert not run(args.writer, "--clone-layout", target, manifest, success=False)
            assert not target.exists()
        result["status"] = "COMPLETE"
        result["unsupported_filesystem_refused"] = True
        device.save(args.output, result)

    with (patch.object(device, "create_disk", stage),
          patch.object(device, "metadata", describe),
          patch.object(device, "order", lambda _: [(0, "clone-layout")]),
          patch.object(device, "validate", verify)):
        device.linux_host(args)


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        guest()
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        print(json.dumps(trial()))
    else:
        main()
