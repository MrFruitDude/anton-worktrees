"""Exercise the existing two-hop archive and checkpoint tools in a private namespace."""
from contextlib import chdir
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import sys

CHUNKS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CHUNKS / name) for name in ("capacity", "metadata", "upper-checkpoint")]

import compare
import capture
from mount_replay import mount_lower, telemetry

RELATIVE = Path("target/debug/deps/libfixture.rmeta")


RESIZED = RELATIVE.with_name("libresized.rmeta")
STAMPED = RELATIVE.with_name("libstamp.rmeta")
LIBRARY = RELATIVE.with_name("libanton_demo.rlib")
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
    contents = (first + middle + last) * 6
    project = root / "compiler"
    project.mkdir()
    data = random_bytes(160 << 10)
    (project / "data.bin").write_bytes(data)
    library_source = project / "lib.rs"
    library_source.write_text(
        'static DATA: &[u8] = include_bytes!("data.bin");\n'
        '#[inline(never)] pub fn sum() -> u64 { DATA.iter().map(|&v| u64::from(v)).sum() }\n')
    built = project / LIBRARY.name
    compare.command("rustc", "--edition=2021", "--crate-name", "anton_demo", "--crate-type=rlib",
                    library_source, "-o", built)
    compiled_library = built.read_bytes()
    (project / "consumer.rs").write_text('fn main() { println!("{}", anton_demo::sum()); }\n')
    (project / "expected").write_text(str(sum(data)))
    groups, rows = [], []
    for ordinal in range(2):
        group = root / "inputs" / f"tree-{ordinal:02}"
        files = {}
        resized = contents + (PEER_SUFFIX if ordinal else b"")
        inputs = [(RELATIVE, contents), (RESIZED, resized), (LIBRARY, compiled_library)]
        if ordinal == 0:
            inputs.append((STAMPED, contents))
        for name, data in inputs:
            path = group / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o640 if ordinal == 1 and name == RELATIVE else 0o644)
            os.utime(path, ns=(1_690_000_000_987_654_321 + ordinal,) * 2)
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
        assert magic in (b"ANTLAB03", b"ANTLAB05")
        handle.seek(index_at)
        index = json.loads(handle.read(archive.stat().st_size - index_at - 24))
    depths = []
    for chunk in index["chunks"]:
        donor = chunk.get("b")
        depths.append(0 if donor is None else depths[donor] + 1)
    assert max(depths) <= 2 and (magic == b"ANTLAB05") == (max(depths) == 2)
    return depths.count(2)


def quiescent(lower, trees):
    assert not mounted(lower) and all(not mounted(tree / "target") for tree in trees)


def compile_and_run(project, tree):
    exe = project / "consumer"
    compare.command("rustc", "--edition=2021", project / "consumer.rs", "--extern",
                    f"anton_demo={tree / LIBRARY}", "-o", exe)
    assert compare.command(exe) == (project / "expected").read_text()
    output_hash = compare.digest(exe)
    exe.unlink()
    return output_hash


def prepare(root, binaries):
    manifest, groups, _, _ = fixture(root)
    archive = root / "base.anton"
    if (binaries / "anton-archive").is_file():
        encoded = json.loads(compare.command(binaries / "anton-archive", "create-indexed", manifest, archive))
        assert encoded["second_hop_chunks"] == verify_depth(archive)
    else:
        encoded = json.loads(compare.command(binaries / "pack-base", "pack", manifest, archive,
                                             "fixed", "4096", "12", "0", "true"))
        assert encoded["second_hop_chunks"] == verify_depth(archive) >= 1
    inventory = {"groups": groups}
    dirs, files, coverage = capture.capture(inventory, verify_content=True)
    assert coverage["captured_files"] == 7 and coverage["rejected_file_paths"] == {}
    reference = root / "python-metadata"
    capture.emit(reference, capture.bind_archive(archive, inventory), dirs, files)
    roots = [group["root"] for group in groups]
    sidecar = root / "base-metadata"
    compare.command(binaries / "checkpoint", "capture-base-metadata", archive, sidecar, *roots)
    assert sidecar.read_bytes() == reference.read_bytes()


def demo(root, binaries, original_namespace):
    root, binaries = root.resolve(), binaries.resolve()
    # AF_UNIX limits the bind name even when the scratch filesystem accepts a long path.
    with chdir(root):
        run_mounted(root, binaries, original_namespace)


def run_mounted(root, binaries, original_namespace):
    assert os.readlink("/proc/self/ns/mnt") != original_namespace
    compare.command("mount", "--make-rprivate", "/")
    for setting in list(os.environ):
        if setting.startswith("GIT_"):
            del os.environ[setting]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    groups = json.loads((root / "inventory.json").read_text())["groups"]
    rows = [(index, name, spec, Path(tree["root"]) / name)
            for index, tree in enumerate(groups) for name, spec in tree["files"].items()]
    contents = (Path(groups[0]["root"]) / RELATIVE).read_bytes()
    archive = root / "base.anton"
    before_archive = compare.digest(archive)
    base_args = ("--base-metadata", root / "base-metadata")

    store = root / "worktrees"
    store.mkdir()
    trees = compare.make_trees(store, groups)
    lower, layers = root / "lower", store / "layers"
    layers.mkdir()
    lower.mkdir()
    empty = root / "empty.json"
    empty.write_text("[]")
    compare.command(binaries / "checkpoint", "pack-metadata", archive, layers, empty, root / "empty-checkpoint")
    study, profile = binaries / "working-set", root / "learned-pages.json"
    generation = before_archive + compare.digest(root / "empty-checkpoint")
    projection = lower / "tree-01/target"
    with mount_lower(compare, binaries / "mount-checkpoint", archive, root / "empty-checkpoint",
                     lower, Path("base.sock"), base_args):
        with compare.connect(layers, trees, lower):
            assert not json.loads(compare.command(study, "scan", projection, generation))["files"]
            assert telemetry(Path("base.sock"))["reads"] == 0
            executable_hash = compile_and_run(root / "compiler", trees[1])
            first_reads = telemetry(Path("base.sock"))["reads"]
            assert first_reads > 0
            profile.write_text(compare.command(study, "scan", projection, generation))
            files = json.loads(profile.read_text())["files"]
            assert str(LIBRARY.relative_to("target")) in [file["path"] for file in files]
            assert telemetry(Path("base.sock"))["reads"] == first_reads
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
    with mount_lower(compare, binaries / "mount-checkpoint", archive, root / "empty-checkpoint",
                     lower, Path("touch.sock"), base_args):
        with compare.connect(layers, trees, lower):
            assert int(compare.command(study, "warm-exact", projection, generation, profile)) >= 4096
            ready = telemetry(Path("touch.sock"))
            assert ready["reads"] > 0
            assert compile_and_run(root / "compiler", trees[1]) == executable_hash
            assert telemetry(Path("touch.sock"))["reads"] == ready["reads"]
            stamped = trees[0] / STAMPED
            os.utime(stamped, ns=(1_749_000_000_321_654_987,) * 2)
            assert stamped.read_bytes() == contents
    records = json.loads(expected.read_text())
    records.append({"path": f"tree-00/{STAMPED}", "before": digest(contents),
                    "after": digest(contents), "bytes": len(contents)})
    expected.write_text(json.dumps(records))
    replacements.append((0, STAMPED, contents, contents))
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
    assert captured["metadata_only_files"] == 1
    shutil.rmtree(layers)
    layers.mkdir()

    with mount_lower(compare, binaries / "mount-checkpoint", archive, sidecar, lower,
                     Path("checkpoint.sock"), base_args):
        with compare.connect(layers, trees, lower):
            assert not any(path.is_file() for path in layers.rglob("*"))
            assert compare.verify(rows, trees, first_edits) == len(rows)
            for index, name, _, source in rows:
                if (index, Path(name)) not in attributes:
                    meta, original = (trees[index] / name).stat(), source.stat()
                    assert (meta.st_mode, meta.st_uid, meta.st_gid, meta.st_mtime_ns) == (
                        original.st_mode, original.st_uid, original.st_gid, original.st_mtime_ns)
                prefix = Path(groups[index]["root"])
                for parent in Path(name).parents:
                    original = (prefix / parent).stat()
                    current = (lower / f"tree-{index:02}" / parent).stat()
                    assert current.st_mode == original.st_mode and current.st_mtime_ns == original.st_mtime_ns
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
    print("PASS: verified archive, existing peer and novel resize checkpoint, two remounted Git worktrees")
    print("PASS: private edit, hashes, base and edited file attributes and projected directory mtimes verified")
    print("PASS: a real rustc recompile used learned pages, issued zero new FUSE reads and ran the same executable")


if __name__ == "__main__":
    if sys.argv[1] == "--prepare":
        prepare(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        demo(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
