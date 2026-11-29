"""Exercise the existing two-hop archive and checkpoint tools in a private namespace."""
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import sys

CHUNKS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CHUNKS / name) for name in ("capacity", "mount", "upper-checkpoint")]

import compare
from check import archive_mount
from mount_replay import mount_lower

RELATIVE = Path("target/debug/deps/libfixture.rmeta")


RESIZED = RELATIVE.with_name("libresized.rmeta")
PEER_SUFFIX = b"peer build"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def edit(path, offset, original):
    edited = bytearray(original)
    edited[offset] ^= 1
    with path.open("r+b") as target:
        target.seek(offset)
        target.write(edited[offset:offset + 1])
        target.flush()
        os.fsync(target.fileno())
    assert path.read_bytes() == edited
    return bytes(edited)


def mounted(path):
    return any(line.split()[4] == str(path) for line in
               Path("/proc/self/mountinfo").read_text().splitlines())


def fixture(root):
    rng = random.Random(583)

    def random_bytes(count):
        return bytes(rng.getrandbits(8) for _ in range(count))

    first = random_bytes(4096)
    middle = first[:2048] + random_bytes(2048)
    last = random_bytes(2048) + middle[2048:]
    contents = first + middle + last
    groups, rows = [], []
    for ordinal in range(2):
        group = root / "inputs" / f"tree-{ordinal:02}"
        files = {}
        resized = contents + (PEER_SUFFIX if ordinal else b"")
        for name, data in [(RELATIVE, contents), (RESIZED, resized)]:
            path = group / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            files[str(name)] = {"bytes": len(data), "sha256": digest(data)}
            rows.append((ordinal, str(name), files[str(name)], path))
        groups.append({"root": str(group), "files": files})
    manifest = root / "inventory.json"
    manifest.write_text(json.dumps({"groups": groups}))
    return manifest, groups, rows, contents


def verify_depth(archive):
    with archive.open("rb") as handle:
        handle.seek(-24, os.SEEK_END)
        index_at, _, magic = struct.unpack("<QQ8s", handle.read(24))
        assert magic == b"ANTLAB05"
        handle.seek(index_at)
        index = json.loads(handle.read(archive.stat().st_size - index_at - 24))
    depths = []
    for chunk in index["chunks"]:
        donor = chunk.get("b")
        depths.append(0 if donor is None else depths[donor] + 1)
    assert max(depths) == 2
    return depths.count(2)


def quiescent(lower, trees):
    assert not mounted(lower) and all(not mounted(tree / "target") for tree in trees)


def demo(root, binaries, original_namespace):
    assert os.readlink("/proc/self/ns/mnt") != original_namespace
    compare.command("mount", "--make-rprivate", "/")
    for setting in list(os.environ):
        if setting.startswith("GIT_"):
            del os.environ[setting]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    manifest, groups, rows, contents = fixture(root)
    archive = root / "base.anton"
    encoded = json.loads(compare.command(binaries / "pack-base", "pack", manifest, archive,
                                         "fixed", "4096", "12", "0", "true"))
    assert encoded["second_hop_chunks"] == verify_depth(archive) >= 1
    before_archive = compare.digest(archive)

    store = root / "worktrees"
    store.mkdir()
    trees = compare.make_trees(store, groups)
    lower, layers = root / "lower", store / "layers"
    layers.mkdir()
    with archive_mount(binaries / "mount-base", archive, lower, root / "base.sock",
                       root / "fuse.log", ("--no-open",)):
        with compare.connect(layers, trees, lower):
            assert compare.verify(rows, trees, {}) == len(rows)
            edited = edit(trees[0] / RELATIVE, 8192 + 21, contents)
            peer = (trees[1] / RESIZED).read_bytes()
            novel = contents[:-12] + b"new"
            replacements = [(0, RELATIVE, contents, edited), (0, RESIZED, contents, peer),
                            (1, RESIZED, peer, novel)]
            (trees[0] / RESIZED).write_bytes(peer)
            (trees[1] / RESIZED).write_bytes(novel)
            first_edits = {(tree, str(path)): digest(after) for tree, path, _, after in replacements}
            assert compare.verify(rows, trees, first_edits) == len(rows)
    quiescent(lower, trees)

    expected = root / "expected.json"
    expected.write_text(json.dumps([
        {"path": f"tree-{tree:02}/{path}", "before": digest(before), "after": digest(after),
         "bytes": len(before), "after_bytes": len(after)}
        for tree, path, before, after in replacements]))
    sidecar = root / "checkpoint"
    captured = json.loads(compare.command(binaries / "checkpoint", "pack", archive, layers,
                                           expected, sidecar))
    assert captured["files"] == 3 and captured["peer_files"] == 1 and captured["sidecar_version"] == 3
    # Capture metadata from the detached upper, including a privately readable
    # peer-matched file. Existing worktrees remain closed until the new mount.
    attributes = {}
    for ordinal, name, _, _ in replacements:
        upper_file = layers / f"upper-{ordinal:02}" / name.relative_to("target")
        if ordinal == 0 and name == RESIZED:
            upper_file.chmod(0o640)
            os.utime(upper_file, ns=(1_700_000_000_123_456_789,) * 2)
        meta = upper_file.stat()
        attributes[(ordinal, name)] = (meta.st_mode, meta.st_uid, meta.st_gid, meta.st_mtime_ns)
    sidecar = root / "checkpoint-with-metadata"
    captured = json.loads(compare.command(binaries / "checkpoint", "pack-metadata", archive,
                                           layers, expected, sidecar))
    assert captured["sidecar_version"] == 5 and captured["peer_files"] == 1
    shutil.rmtree(layers)
    layers.mkdir()

    with mount_lower(compare, binaries / "mount-checkpoint", archive, sidecar, lower,
                     root / "checkpoint.sock"):
        with compare.connect(layers, trees, lower):
            assert not any(path.is_file() for path in layers.rglob("*"))
            assert compare.verify(rows, trees, first_edits) == len(rows)
            for ordinal, name, _, final in replacements:
                path = trees[ordinal] / name
                meta = path.stat()
                assert meta.st_size == len(final) and os.listxattr(path) == []
                assert (meta.st_mode, meta.st_uid, meta.st_gid, meta.st_mtime_ns) == attributes[(ordinal, name)]
            other = edit(trees[1] / RELATIVE, 4096 + 21, contents)
            assert (layers / "upper-01" / RELATIVE.relative_to("target")).is_file()
            assert not any(path.is_file() for path in (layers / "upper-00").rglob("*"))
            assert compare.verify(rows, trees, {**first_edits, (1, str(RELATIVE)): digest(other)}) == len(rows)
            assert compare.digest(lower / "tree-00" / RELATIVE) == digest(edited)
            assert compare.digest(lower / "tree-01" / RELATIVE) == digest(contents)
    quiescent(lower, trees)
    assert compare.digest(archive) == before_archive
    print("PASS: V5 depth-two archive, existing peer and novel resize checkpoint, two remounted Git worktrees")
    print("PASS: empty writable uppers on reopen, private edit, hashes and edited-file mode, owner and mtime verified")


if __name__ == "__main__":
    demo(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
