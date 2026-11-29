"""Smoke-test an unpacked Linux checkpoint bundle without a compiler or installer."""

import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import random
import stat
import subprocess
import sys
import tempfile
import time


RELATIVES = [Path(f"target/debug/deps/libfixture{i}.rlib") for i in range(2)]


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def attrs(path):
    info = path.stat()
    return dict(mode=stat.S_IMODE(info.st_mode), mtime_ns=info.st_mtime_ns,
                uid=info.st_uid, gid=info.st_gid)


def record(path):
    return dict(bytes=path.stat().st_size, sha256=digest(path))


def fixture(root):
    repo = root / "git"
    run("git", "init", "--quiet", "--initial-branch=main", repo)
    (repo / ".gitignore").write_text("/target/\n")
    (repo / "tracked.txt").write_text("fixture\n")
    run("git", "-C", repo, "add", ".")
    run("git", "-C", repo, "-c", "user.name=Smoke", "-c", "user.email=smoke@example.invalid",
        "commit", "--quiet", "-m", "fixture")
    rng = random.Random(7452)
    trees, groups, expected, directories = [], [], {}, {}
    for ordinal in range(2):
        tree = root / f"view-{ordinal:02}"
        run("git", "-C", repo, "worktree", "add", "--quiet", "--detach", tree, "HEAD")
        trees.append(tree)
        files = {}
        for number, relative in enumerate(RELATIVES):
            path = tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(rng.randbytes((88 + number * 8 + ordinal * 4) << 10))
            path.chmod(0o600 if number == 0 else 0o640)
            stamp = 1_700_000_000_123_456_789 + ordinal * 10 + number
            os.utime(path, ns=(stamp, stamp))
            files[relative.as_posix()] = record(path)
            expected[f"tree-{ordinal:02}/{relative}"] = files[relative.as_posix()] | attrs(path)
        for number, relative in enumerate(RELATIVES[0].parents):
            path = tree / relative
            stamp = 1_701_000_000_987_654_321 + ordinal * 10 + number
            os.utime(path, ns=(stamp, stamp))
            name = Path(f"tree-{ordinal:02}") / relative
            directories[name.as_posix()] = attrs(path)
        groups.append(dict(root=str(tree), files=files))
        assert run("git", "-C", tree, "status", "--porcelain=v1") == ""
    (root / "inventory.json").write_text(json.dumps(dict(groups=groups)))
    (root / "oracle.json").write_text(json.dumps(dict(files=expected, directories=directories)))
    return trees


@contextmanager
def lower_mount(root, binary, attempt):
    lower = root / "lower"
    lower.mkdir(exist_ok=True)
    flags = ["--block-cache"] if attempt == "reopen" else []
    with (root / "mount.log").open("w") as log:
        child = subprocess.Popen([binary, root / "base.anton", root / "empty.side", lower,
                                  f"{attempt}.sock", "--base-metadata", root / "base-metadata", "--no-open", *flags],
                                 cwd=root, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 12
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError((root / "mount.log").read_text())
                time.sleep(0.01)
            assert os.statvfs(lower).f_flag & os.ST_RDONLY
            yield lower
        finally:
            if os.path.ismount(lower):
                run("umount", lower)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        assert child.returncode == 0


def storage(root, lower):
    stack = ExitStack()
    try:
        for index in range(2):
            active = root / f"view-{index:02}/target"
            upper, work = (root / "layers" / f"{kind}-{index:02}" for kind in ("upper", "work"))
            upper.mkdir(exist_ok=True)
            work.mkdir(exist_ok=True)
            src = lower / f"tree-{index:02}/target"
            options = f"lowerdir={src},upperdir={upper},workdir={work},userxattr,index=off"
            run("mount", "-t", "overlay", "overlay", "-o", options, active)
            stack.callback(run, "umount", active)
    except BaseException:
        stack.close()
        raise
    return stack


def view(root, archive_name):
    name, relative = archive_name.split("/", 1)
    return root / f"view-{name.removeprefix('tree-')}" / relative


def scoped_metadata(path, expected):
    wanted = {key: expected[key] for key in ("mode", "mtime_ns")}
    wanted |= dict(uid=os.geteuid(), gid=os.getegid())
    assert attrs(path) == wanted
    assert os.listxattr(path) == []


def mounted(root, binary, previous_ns):
    assert os.readlink("/proc/self/ns/mnt") != previous_ns
    oracle = json.loads((root / "oracle.json").read_text())
    files, directories = oracle["files"], oracle["directories"]
    changed_name = f"tree-00/{RELATIVES[0]}"
    peer_name = f"tree-01/{RELATIVES[0]}"
    changed, peer = view(root, changed_name), view(root, peer_name)
    after_hash = None
    for attempt in ("first", "reopen"):
        with lower_mount(root, binary, attempt) as lower:
            with storage(root, lower):
                for name, expected in files.items():
                    archive_path, merged = lower / name, view(root, name)
                    scoped_metadata(archive_path, expected)
                    expected_bytes = {key: expected[key] for key in ("bytes", "sha256")}
                    assert record(archive_path) == expected_bytes
                    if attempt == "reopen" and name == changed_name:
                        assert record(merged) == (expected_bytes | {"sha256": after_hash})
                    else:
                        assert record(merged) == expected_bytes
                        scoped_metadata(merged, expected)
                for name, expected in directories.items():
                    scoped_metadata(lower / name, expected)
                for index in range(2):
                    assert run("git", "-C", root / f"view-{index:02}", "status", "--porcelain=v1") == ""
                if attempt == "first":
                    with changed.open("r+b") as handle:
                        initial = handle.read(1)[0]
                        handle.seek(0)
                        handle.write(bytes([initial ^ 1]))
                        handle.flush()
                        os.fsync(handle.fileno())
                    after_hash = digest(changed)
                    assert after_hash != files[changed_name]["sha256"]
                    assert digest(peer) == files[peer_name]["sha256"]
                    assert digest(lower / changed_name) == files[changed_name]["sha256"]
    assert not os.path.ismount(root / "lower")
    assert not any(os.path.ismount(root / f"view-{index:02}/target") for index in range(2))
    for name, expected in files.items():
        path = view(root, name)
        assert digest(path) == expected["sha256"]
        scoped_metadata(path, expected)
    print(json.dumps(dict(files=files, directories=directories, mounts_closed=True,
                          verified_files_per_mount=len(files), verified_lower_dirs_per_mount=len(directories),
                          block_cache_on_reopen=True,
                          independent_write=dict(path=changed_name, before_sha256=files[changed_name]["sha256"],
                                                 after_sha256=after_hash, persisted_after_reopen=True,
                                                 peer_and_native_source_unchanged=True))))


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--mounted":
        mounted(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--scratch", type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--output", type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    tools = {name: args.bin_dir / name for name in ("anton-archive", "anton-checkpoint", "anton-checkpoint-mount")}
    assert all(path.is_file() and os.access(path, os.X_OK) for path in tools.values())
    report = dict(archive_version=run(tools["anton-archive"], "--version"),
                  binary_sha256={name: digest(path) for name, path in tools.items()})
    with tempfile.TemporaryDirectory(prefix="bundle-", dir=args.scratch) as temp:
        root = Path(temp)
        trees = fixture(root)
        archive, metadata, side = (root / name for name in ("base.anton", "base-metadata", "empty.side"))
        writer, checkpoint = tools["anton-archive"], tools["anton-checkpoint"]
        report["create"] = json.loads(run(writer, "create-indexed", root / "inventory.json", archive))
        report["archive_magic"] = archive.read_bytes()[-8:].decode("ascii")
        assert report["archive_magic"] in ("ANTLAB03", "ANTLAB05")
        report["check"] = json.loads(run(checkpoint, "verify-base", archive))
        assert report["check"]["files_verified"] == 4
        report["metadata"] = json.loads(run(checkpoint, "capture-base-metadata", archive, metadata, *trees))
        assert report["metadata"]["files"] == 4 and report["metadata"]["directories"] == 8
        assert metadata.read_bytes()[:8] == b"ANTMETA1"
        (root / "layers").mkdir()
        (root / "empty.json").write_text("[]\n")
        report["empty_checkpoint"] = json.loads(run(checkpoint, "pack-metadata",
                                                    archive, root / "layers", root / "empty.json", side))
        report["created_sha256"] = dict(archive=digest(archive), metadata=digest(metadata), checkpoint=digest(side))
        parent_ns = os.readlink("/proc/self/ns/mnt")
        report["runtime"] = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                                          sys.executable, "-B", __file__, "--mounted",
                                          root, tools["anton-checkpoint-mount"], parent_ns))
        assert report["created_sha256"] == dict(archive=digest(archive), metadata=digest(metadata), checkpoint=digest(side))
    report.update(state="complete", scratch_removed=not root.exists(), verifier_sha256=digest(Path(__file__)))
    output = json.dumps(report, indent=2) + "\n"
    if args.output is None:
        print(output, end="")
    else:
        with args.output.open("x") as stream:
            stream.write(output)


if __name__ == "__main__":
    main()
