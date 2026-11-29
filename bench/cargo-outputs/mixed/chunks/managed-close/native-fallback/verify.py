"""Retain and reopen native writable OverlayFS layers over an existing checkpoint."""

import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve().parent
helpers = runpy.run_path(str(HERE.parents[4] / "results/checkpoint-tools/bundled/verify.py"))
run, digest = helpers["run"], helpers["digest"]
CARGO = Path("target/debug/deps")
PRIOR = CARGO / "libfixture0.rlib"
REMOVE = CARGO / "libfixture1.rlib"
RENAME = CARGO / "libmove.rlib"
MODE = CARGO / "libmode.rlib"
LIBC = ctypes.CDLL(None, use_errno=True)


def fixture(root, tools):
    first, second = helpers["fixture"](root)
    data = json.loads((root / "inventory.json").read_text())
    for ordinal, (tree, group) in enumerate(zip((first, second), data["groups"])):
        for relative, byte in ((RENAME, 63), (MODE, 91)):
            owned = tree / relative
            owned.write_bytes(bytes([byte + ordinal]) * (80 << 10))
            owned.chmod(0o644)
            os.utime(owned, ns=(1700000555123456789,) * 2)
            group["files"][str(relative)] = helpers["record"](owned)
    (root / "inventory.json").write_text(json.dumps(data))
    base, attributes = root / "base.anton", root / "base-metadata"
    run(tools / "anton-archive", "create-indexed", root / "inventory.json", base)
    captured = json.loads(run(tools / "anton-checkpoint", "capture-base-metadata", base, attributes, first, second))
    assert captured["files"] == 8
    original, successor = (data["groups"][i]["files"][str(PRIOR)] for i in range(2))
    stage = root / "prior-layers/upper-00" / PRIOR.relative_to("target")
    stage.parent.mkdir(parents=True)
    stage.write_bytes((second / PRIOR).read_bytes())
    stage.chmod(0o640)
    os.utime(stage, ns=(1700000111222333444,) * 2)
    (root / "expected.json").write_text(json.dumps([dict(
        path=f"tree-00/{PRIOR}", before=original["sha256"], after=successor["sha256"],
        bytes=original["bytes"], after_bytes=successor["bytes"])]))
    (root / "empty.json").write_text("[]\n")
    (root / "unmodified-layers").mkdir()
    (root / "wrong-view").mkdir()
    report = dict(captured=captured, original=original, successor=successor)
    (root / "base-report.json").write_text(json.dumps(report))


@contextmanager
def lower(root, binary, checkpoint, name, include_base_metadata=True):
    path, sock = root / "lower", root / f"{name}.sock"
    path.mkdir(exist_ok=True)
    metadata = ("--base-metadata", root / "base-metadata") if include_base_metadata else ()
    with (root / "mount.log").open("wb") as log:
        daemon = subprocess.Popen([binary, root / "base.anton", checkpoint, path, sock,
                                   *metadata, "--no-open"],
                                  stdout=log, stderr=log)
    try:
        until = time.monotonic() + 10
        while not os.path.ismount(path):
            if daemon.poll() is not None or time.monotonic() > until:
                raise RuntimeError((root / "mount.log").read_text())
            time.sleep(0.01)
        assert os.statvfs(path).f_flag & os.ST_RDONLY
        yield path
    finally:
        if os.path.ismount(path):
            run("umount", path)
        try:
            daemon.wait(timeout=5)
        except subprocess.TimeoutExpired:
            daemon.kill()
            daemon.wait(timeout=5)
    assert daemon.returncode == 0


def overlay(stack, store, view, source, index):
    upper, work = store / f"upper-{index:02}", store / f"work-{index:02}"
    upper.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    options = f"lowerdir={source}/tree-{index:02}/target,upperdir={upper},workdir={work},userxattr,index=off"
    run("mount", "-t", "overlay", "overlay", "-o", options, view)
    stack.callback(run, "umount", view)


def native_changes(target, check_reader=False):
    deps = target / "debug/deps"
    moved = deps / "renamed.rlib"
    with (deps / RENAME.name).open("rb") as reader:
        original = reader.read()
        (deps / REMOVE.name).unlink()
        (deps / RENAME.name).rename(moved)
        if check_reader:
            assert reader.read() == b""
            reader.seek(0)
            assert reader.read() == original == moved.read_bytes()
            assert LIBC.umount2(os.fsencode(target), 0) == -1
            assert ctypes.get_errno() == errno.EBUSY and os.path.ismount(target)
    added, hard = deps / "native-add.bin", deps / "native-hard.bin"
    added.write_bytes(b"added only to the native writable layer")
    os.link(added, hard)
    with hard.open("ab") as handle:
        handle.write(b"+hardlink")
    os.symlink("renamed.rlib", deps / "native-link")
    os.setxattr(added, "user.fixture", b"retained")
    (deps / MODE.name).chmod(0o600)
    os.utime(deps / MODE.name, ns=(1700000222333444555,) * 2)
    directory = target / "empty-only"
    directory.mkdir(mode=0o710)
    os.utime(directory, ns=(1700000777888999000,) * 2)
    (target / "debug").chmod(0o751)
    os.utime(target / "debug", ns=(1700000333444555666,) * 2)


def snapshot(target):
    rows = {}
    for path in sorted(target.rglob("*")):
        meta = path.lstat()
        item = dict(mode=stat.S_IMODE(meta.st_mode), uid=meta.st_uid, gid=meta.st_gid, mtime_ns=meta.st_mtime_ns)
        item["xattrs"] = {name: os.getxattr(path, name, follow_symlinks=False).hex()
                          for name in sorted(os.listxattr(path, follow_symlinks=False))}
        if stat.S_ISLNK(meta.st_mode):
            item.update(type="symlink", link=os.readlink(path))
        elif stat.S_ISDIR(meta.st_mode):
            item["type"] = "directory"
        else:
            assert stat.S_ISREG(meta.st_mode)
            item.update(type="file", size=meta.st_size, sha256=digest(path), links=meta.st_nlink)
        rows[path.relative_to(target).as_posix()] = item
    return rows


def hardlink_identity(target):
    deps = target / "debug/deps"
    one, two = (deps / "native-add.bin").stat(), (deps / "native-hard.bin").stat()
    assert (one.st_dev, one.st_ino, one.st_nlink) == (two.st_dev, two.st_ino, 2)


def layer_identity(store):
    return {path.name: (path.stat().st_dev, path.stat().st_ino) for path in store.iterdir()}


def mounted_trial(root, binaries, parent):
    assert os.readlink("/proc/self/ns/mnt") != parent
    tool, daemon = (binaries / name for name in ("anton-checkpoint", "anton-checkpoint-mount"))
    archive, meta = root / "base.anton", root / "base-metadata"
    prior, empty = root / "prior.side", root / "empty.side"
    packed = json.loads(run(tool, "pack-metadata", archive, root / "prior-layers", root / "expected.json", prior))
    assert packed["sidecar_version"] == 5 and packed["peer_files"] == 1
    run(tool, "pack-metadata", archive, root / "unmodified-layers", root / "empty.json", empty)
    immutable = {file.name: digest(file) for file in (archive, meta, prior, empty)}
    first, second, wrong = (root / folder / "target" for folder in ("view-00", "view-01", "wrong-view"))
    wrong.mkdir()
    store, replicated = root / "original-layers", root / "replicated-layers"
    report = json.loads((root / "base-report.json").read_text())
    preceding = PRIOR.relative_to("target").as_posix()

    with lower(root, daemon, prior, "original") as source, ExitStack() as mounts:
        overlay(mounts, store, first, source, 0)
        overlay(mounts, store, second, source, 1)
        overlay(mounts, replicated, wrong, source, 0)
        baseline = snapshot(second)
        initial = snapshot(first)
        assert digest(first / preceding) == report["successor"]["sha256"]
        native_changes(first, check_reader=True)
        native_changes(wrong)
        hardlink_identity(first)
        hardlink_identity(wrong)
        before = snapshot(first)
        for removed in (REMOVE, RENAME):
            assert removed.relative_to("target").as_posix() not in before
        mode_path = MODE.relative_to("target").as_posix()
        assert before[mode_path]["sha256"] == initial[mode_path]["sha256"]
        assert (before[mode_path]["mode"], before[mode_path]["mtime_ns"]) == (0o600, 1700000222333444555)
        assert snapshot(second) == baseline
        assert not (store / "upper-00" / preceding).exists()

    folder_ids = layer_identity(store)
    rel = REMOVE.relative_to("target")
    whiteout = store / "upper-00" / rel
    marker = whiteout.lstat()
    marker_xattrs = os.listxattr(whiteout)
    assert stat.S_ISCHR(marker.st_mode) or "user.overlay.whiteout" in marker_xattrs
    marker_device = [os.major(marker.st_rdev), os.minor(marker.st_rdev)] if stat.S_ISCHR(marker.st_mode) else None
    attempted = root / "new.side"
    failure = subprocess.run([tool, "pack-metadata", archive, store, root / "empty.json", attempted],
                             text=True, capture_output=True, timeout=30)
    assert failure.returncode != 0 and not attempted.exists() and "upper" in failure.stderr
    rejection = failure.stderr.replace(str(root), "<scratch>").strip()

    with lower(root, daemon, prior, "reattached") as source, ExitStack() as mounts:
        overlay(mounts, store, first, source, 0)
        overlay(mounts, store, second, source, 1)
        assert snapshot(first) == before
        assert snapshot(second) == baseline
        assert (first / "empty-only").is_dir() and not any((first / "empty-only").iterdir())
        hardlink_identity(first)
        for worktree in (first.parent, second.parent):
            assert run("git", "-C", worktree, "status", "--porcelain=v1") == ""
    assert layer_identity(store) == folder_ids

    with lower(root, daemon, empty, "wrong-prior") as source, ExitStack() as mounts:
        overlay(mounts, replicated, wrong, source, 0)
        stale = snapshot(wrong)
        assert stale[preceding]["sha256"] == report["original"]["sha256"]
        assert stale[preceding]["sha256"] != before[preceding]["sha256"]
        for relative in ("native-add.bin", "native-hard.bin", "native-link", "renamed.rlib"):
            name = f"debug/deps/{relative}"
            assert stale[name].get("sha256", stale[name].get("link")) == before[name].get("sha256", before[name].get("link"))
        hardlink_identity(wrong)

    with lower(root, daemon, prior, "missing-metadata", include_base_metadata=False) as source, ExitStack() as mounts:
        overlay(mounts, replicated, wrong, source, 1)
        base_file = wrong / preceding
        unadorned = helpers["attrs"](base_file)
        assert digest(base_file) == baseline[preceding]["sha256"]
        assert (unadorned["mode"], unadorned["mtime_ns"]) == (0o644, 0)
        assert baseline[preceding]["mode"] != unadorned["mode"]
    assert not any(os.path.ismount(path) for path in (first, second, wrong, root / "lower"))
    assert {file.name: digest(file) for file in (archive, meta, prior, empty)} == immutable
    report.update(layer_reused=True, sibling_unchanged=True, open_reader="rename preserved bytes; umount EBUSY",
                  archived_inputs_sha256=immutable,
                  whiteout=dict(character_device=marker_device, xattrs=marker_xattrs),
                  mount_options=["userxattr", "index=off"], pack_rejection=rejection,
                  mounted_paths_readback=before, prior_pack=packed,
                  predecessor_control=dict(correct=before[preceding], empty=stale[preceding]),
                  base_metadata_control=dict(correct=baseline[preceding], bare=unadorned, bytes_unchanged=True),
                  mounts_closed=True)
    print(json.dumps(report))


def main():
    if len(sys.argv) == 5 and sys.argv[1] == "--guest":
        mounted_trial(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("bin-dir", "scratch", "output"):
        parser.add_argument(f"--{key}", type=lambda path: Path(path).resolve(), required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="old-upper-", dir=args.scratch) as tmp:
        root = Path(tmp)
        fixture(root, args.bin_dir)
        passed = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                                sys.executable, "-B", __file__, "--guest", root, args.bin_dir,
                                os.readlink("/proc/self/ns/mnt")))
    passed.update(state="complete", scratch_removed=not root.exists(),
                  kernel=os.uname().release,
                  verifier_sha256=digest(Path(__file__)),
                  binary_sha256={name: digest(args.bin_dir / name) for name in
                                 ("anton-archive", "anton-checkpoint", "anton-checkpoint-mount")})
    with args.output.open("x") as output:
        json.dump(passed, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
