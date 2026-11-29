"""Check released anton-archive V5 output against the Linux checkpoint kit."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import runpy
import stat
import struct
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
CHUNKS = REPO / "bench/cargo-outputs/mixed/chunks"
ARCHIVE_TAG = "archive-v0.1.0-alpha.2"
CHECKPOINT_TAG = "checkpoint-v0.1.0-alpha.1"
capacity = runpy.run_path(str(CHUNKS / "capacity/compare.py"))
mount_lower = runpy.run_path(str(CHUNKS / "upper-checkpoint/mount_replay.py"))["mount_lower"]


def command(*args, **kwargs):
    result = subprocess.run(args, capture_output=True, text=True, timeout=300, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def binaries(root):
    source, install = root / "released", root / "binroot"
    source.mkdir()
    checkpoint_sources = ("upper-checkpoint/src", "metadata/src", "metadata/capture.py", "working-set/src",
                          "working-set/session/src", "hot-capacity/pin/src")
    checkpoint_paths = [str((CHUNKS / path).relative_to(REPO)) for path in checkpoint_sources]
    commits = {}
    for tag, paths in ((ARCHIVE_TAG, ["crates/anton-archive"]),
                       (CHECKPOINT_TAG, ["crates/anton-checkpoint-tools", *checkpoint_paths])):
        commits[tag] = command("git", "-C", REPO, "rev-parse", f"{tag}^{{commit}}")
        released = subprocess.check_output(["git", "-C", REPO, "archive", commits[tag], *paths], timeout=30)
        subprocess.run(["tar", "-xf", "-", "-C", source], input=released, check=True, timeout=30)
    build = os.environ | {"CARGO_TARGET_DIR": str(root / "build"), "TMPDIR": str(root / "tmp")}
    for package in (source / "crates/anton-archive", source / "crates/anton-checkpoint-tools"):
        command("cargo", "install", "--locked", "--offline", "--path", package, "--root", install, env=build)
    return install / "bin", commits


def fixture(root):
    repo = root / "repo"
    command("git", "init", "--quiet", "--initial-branch=main", repo)
    command("git", "-C", repo, "config", "user.name", "Test")
    command("git", "-C", repo, "config", "user.email", "test@example.invalid")
    (repo / ".gitignore").write_text("/target/\n")
    members = [f"fixture{index}" for index in range(4)]
    (repo / "Cargo.toml").write_text(f"[workspace]\nresolver = \"2\"\nmembers = {json.dumps(members)}\n")
    rng = random.Random(979)
    cargo_env = {k: v for k, v in os.environ.items() if k not in ("CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR")}
    for member in members:
        crate = repo / member
        (crate / "src").mkdir(parents=True)
        (crate / "Cargo.toml").write_text(
            f"[package]\nname = \"{member}\"\nversion = \"0.1.0\"\nedition = \"2021\"\n")
        (crate / "src/lib.rs").write_text("pub static DATA: &[u8] = include_bytes!(\"data.bin\");\n")
        (crate / "src/data.bin").write_bytes(rng.randbytes(160 << 10))
    command("cargo", "generate-lockfile", "--offline", cwd=repo, env=cargo_env)
    command("git", "-C", repo, "add", ".")
    command("git", "-C", repo, "commit", "--quiet", "-m", "initial")
    trees = [root / "native-00", root / "native-01"]
    command("git", "-C", repo, "worktree", "add", "--quiet", "--detach", trees[0], "HEAD")

    extra = repo / members[0] / "src/data.bin"
    with extra.open("ab") as stream:
        stream.write(rng.randbytes(32 << 10))
    command("git", "-C", repo, "commit", "--quiet", "-am", "grow one input")
    command("git", "-C", repo, "worktree", "add", "--quiet", "--detach", trees[1], "HEAD")
    worktrees = command("git", "-C", repo, "worktree", "list", "--porcelain")
    assert all(f"worktree {tree}" in worktrees for tree in trees)
    groups = []
    for tree in trees:
        command("cargo", "build", "--locked", "--offline", "--workspace", "--release", cwd=tree, env=cargo_env)
        paths = sorted((tree / "target/release/deps").glob("libfixture*.rlib"))
        assert len(paths) == 4
        rows = {}
        for index, path in enumerate(paths):
            info = path.stat()
            assert (64 << 10) <= info.st_size <= (256 << 20)
            # Cargo may link its alias in target/release to the canonical deps output.
            for alias in (tree / "target/release").glob("libfixture*.rlib"):
                if alias.stat().st_ino == info.st_ino:
                    alias.unlink()
            assert path.stat().st_nlink == 1
            path.chmod(0o640 if index == 0 else 0o644)
            os.utime(path, ns=(1_700_000_900_123_000_000 + index + len(groups) * 10,) * 2)
            rows[path.relative_to(tree).as_posix()] = dict(bytes=path.stat().st_size, sha256=digest(path))
        assert command("git", "-C", tree, "status", "--porcelain=v1") == ""
        groups.append(dict(root=str(tree), files=rows))
    return trees, dict(groups=groups)


def header(path):
    with path.open("rb") as stream:
        stream.seek(-24, os.SEEK_END)
        offset, dictionary, magic = struct.unpack("<QQ8s", stream.read(24))
        stream.seek(offset)
        index = json.loads(stream.read(path.stat().st_size - offset - 24))
    depths = []
    for chunk in index["chunks"]:
        depths.append(depths[chunk["b"]] + 1 if "b" in chunk else 0)
    return dict(magic=magic.decode(), dictionary_bytes=dictionary, index_offset=offset,
                index_fields=sorted(index), maximum_donor_depth=max(depths), sha256=digest(path),
                index_entries=len(index["items"]))


def verify_view(trees, records):
    for ordinal, tree in enumerate(trees):
        seen = {path.relative_to(tree).as_posix() for path in (tree / "target").rglob("*") if path.is_file()}
        wanted = {name for (number, name) in records if number == ordinal}
        assert seen == wanted
        for name in wanted:
            path = tree / name
            prior = records[ordinal, name]
            info = path.stat()
            assert (info.st_size, digest(path), stat.S_IMODE(info.st_mode), info.st_mtime_ns) == prior
            assert (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid())
            assert os.listxattr(path) == []
        assert command("git", "-C", tree, "status", "--porcelain=v1") == ""
    return len(records)


def mounted(root, parent_ns):
    assert os.readlink("/proc/self/ns/mnt") != parent_ns
    from types import SimpleNamespace
    compare = SimpleNamespace(command=command)
    kit = root / "binroot/bin"
    archive, base = root / "base.anton", root / "base-metadata"
    groups = json.loads((root / "inventory.json").read_text())["groups"]
    trees = [Path(group["root"]) for group in groups]
    rows = {}
    for ordinal, group in enumerate(groups):
        for name, entry in group["files"].items():
            info = (trees[ordinal] / name).stat()
            rows[ordinal, name] = (entry["bytes"], entry["sha256"], stat.S_IMODE(info.st_mode), info.st_mtime_ns)
    pair = [next(name for name in group["files"] if "/libfixture0-" in name) for group in groups]
    before, donor = rows[0, pair[0]], rows[1, pair[1]]
    assert donor[0] > before[0] and donor[1] != before[1]

    lower, layers, fresh = (root / name for name in ("lower", "edit-layers", "fresh-layers"))
    for path in (lower, layers, fresh):
        path.mkdir()
    empty_manifest, changes = root / "empty.json", root / "changes.json"
    empty_manifest.write_text("[]")
    empty, checkpoint = root / "empty.side", root / "checkpoint.side"
    tool = kit / "anton-checkpoint"
    binary = kit / "anton-checkpoint-mount"
    command(tool, "pack-metadata", archive, layers, empty_manifest, empty)

    with mount_lower(compare, binary, archive, empty, lower, root / "base.sock",
                     extra_args=("--base-metadata", base)):
        with capacity["connect"](layers, trees, lower):
            first_seen = verify_view(trees, rows)
            edited = trees[0] / pair[0]
            edited.write_bytes((trees[1] / pair[1]).read_bytes())
            edited.chmod(0o600)
            stamp = 1_711_000_000_765_432_109
            os.utime(edited, ns=(stamp, stamp))
    changes.write_text(json.dumps([dict(path=f"tree-00/{pair[0]}", before=before[1], after=donor[1],
                                      bytes=before[0], after_bytes=donor[0])]))
    packed = json.loads(command(tool, "pack-metadata", archive, layers, changes, checkpoint))
    assert packed["peer_files"] == 1 and packed["sidecar_version"] == 5
    rows[0, pair[0]] = (*donor[:2], 0o600, stamp)
    with mount_lower(compare, binary, archive, checkpoint, lower, root / "reopen.sock",
                     extra_args=("--base-metadata", base)):
        with capacity["connect"](fresh, trees, lower):
            reopened = verify_view(trees, rows)
            assert not any(path.is_file() for path in fresh.rglob("*"))
    assert not os.path.ismount(lower) and all(not os.path.ismount(tree / "target") for tree in trees)
    # The untouched native Cargo output is visible again after detaching both overlays.
    assert digest(trees[0] / pair[0]) == before[1]
    print(json.dumps(dict(mounted_base_files=first_seen, reopened_files=reopened,
                          packed=packed, checkpoint_sha256=digest(checkpoint), before_size=before[0],
                          after_size=donor[0], isolated_native_source=True, mounts_closed=True)))


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--mounted":
        mounted(Path(sys.argv[2]), sys.argv[3])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--output", type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="base-writer-", dir=args.scratch) as temporary:
        root = Path(temporary)
        (root / "tmp").mkdir()
        os.environ["TMPDIR"] = str(root / "tmp")
        kit, commits = binaries(root)
        capture = runpy.run_path(str(root / "released" / CHUNKS.relative_to(REPO) / "metadata/capture.py"))
        writer, tool = kit / "anton-archive", kit / "anton-checkpoint"
        version = command(writer, "--version")
        assert version == "anton-archive 0.1.0-alpha.2"
        trees, inventory = fixture(root)
        inventory_file = root / "inventory.json"
        inventory_file.write_text(json.dumps(inventory))
        archive = root / "base.anton"
        report = dict(release_commits=commits, writer_version=version,
                      writer_sha256=digest(writer), checkpoint_sha256=digest(tool),
                      mount_sha256=digest(kit / "anton-checkpoint-mount"))
        report["pack"] = json.loads(command(writer, "create-indexed", inventory_file, archive))
        report["archive"] = header(archive)
        assert report["archive"]["magic"] == "ANTLAB05"
        report["writer_check"] = json.loads(command(writer, "check", archive))
        report["checkpoint_check"] = json.loads(command(tool, "verify-base", archive))
        assert report["writer_check"]["files_verified"] == report["checkpoint_check"]["files_verified"] == 8
        listed = [json.loads(line) for line in command(writer, "list", archive).splitlines()]
        wanted = {f"tree-{i:02}/{name}": record for i, group in enumerate(inventory["groups"])
                  for name, record in group["files"].items()}
        assert {row["path"]: {key: row[key] for key in ("bytes", "sha256")} for row in listed} == wanted
        report["entries"] = listed

        dirs, files, coverage = capture["capture"](inventory, verify_content=True)
        assert coverage["captured_files"] == 8 and not coverage["rejected_file_paths"]
        capture["emit"](root / "base-metadata", capture["bind_archive"](archive, inventory), dirs, files)
        report["base_metadata"] = coverage

        directory_archive = root / "unfiltered.anton"
        command(writer, "create", directory_archive, *(tree / "target" for tree in trees))
        first = json.loads(command(writer, "list", directory_archive).splitlines()[0])["path"]
        assert first.startswith("tree-00/") and not first.startswith("tree-00/target/")
        assert json.loads(command(tool, "verify-base", directory_archive))["files_verified"] > 8
        try:
            capture["bind_archive"](directory_archive, inventory)
        except capture["Unsupported"] as error:
            assert str(error) == "archive_does_not_match_inventory"
        else:
            raise AssertionError("unfiltered archive bound to indexed checkpoint inventory")
        report["directory_mode_control"] = dict(first_path=first, checkpoint_reader_decodes=True,
                                                bind_error="archive_does_not_match_inventory")

        parent = os.readlink("/proc/self/ns/mnt")
        report["checkpoint_mount"] = json.loads(command("unshare", "-Urnm", "--propagation", "private",
                                                       "--", sys.executable, "-B", __file__, "--mounted",
                                                       root, parent))
        assert digest(archive) == report["archive"]["sha256"]
    report.update(state="complete", scratch_removed=not root.exists(), verifier_sha256=digest(Path(__file__)))
    with args.output.open("x") as out:
        json.dump(report, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
