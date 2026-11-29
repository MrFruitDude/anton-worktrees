"""Test the identity boundary of four writable overlays sharing one FUSE lower."""

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import itertools
import json
import mmap
import os
from pathlib import Path
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time

REL = Path("target/release/deps/libzerocopy-b3fd1b6cf1382ff7.rlib")
LIBRARY = "289de6d3c59af546664ff84c12f05e6f13d21fefd8b6b0f3b5c2af53d7a62be3"
STAMP = 1701111222333444555
SIZE = 15_778_882


def run(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout.strip()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def mount_lower(root, binary, checkpoint, label):
    path, socket = root / "lower", root / f"{label}.sock"
    path.mkdir(exist_ok=True)
    with (root / "mount.log").open("wb") as log:
        child = subprocess.Popen([binary, root / "base.anton", checkpoint, path, socket,
                                  "--base-metadata", root / "base-metadata", "--no-open"],
                                 stdout=log, stderr=log)
    try:
        deadline = time.monotonic() + 10
        while not os.path.ismount(path):
            if child.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError((root / "mount.log").read_text())
            time.sleep(0.01)
        assert os.statvfs(path).f_flag & os.ST_RDONLY
        yield path
    finally:
        if os.path.ismount(path):
            run("umount", path)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    assert child.returncode == 0


def projection(root, args):
    trees = [root / f"source-{index}" for index in range(4)]
    groups = []
    for index, tree in enumerate(trees):
        artifact = tree / REL
        artifact.parent.mkdir(parents=True)
        if index == 0 and args.archive:
            run(args.writer, "extract", args.archive, f"tree-00/{REL}", artifact)
            assert digest(artifact) == LIBRARY and artifact.stat().st_size == SIZE
        elif index == 0:
            artifact.write_bytes(b"!" + random.Random(7452).randbytes((96 << 10) - 1))
        else:
            shutil.copyfile(trees[0] / REL, artifact)
        artifact.chmod(0o640)
        assert artifact.stat().st_nlink == 1
        for path in (artifact, *(tree / parent for parent in REL.parents if parent.parts)):
            os.utime(path, ns=(STAMP, STAMP))
        record = dict(bytes=artifact.stat().st_size, sha256=digest(artifact))
        groups.append(dict(root=str(tree), files={str(REL): record}))
    assert all(group["files"][str(REL)] == record for group in groups)
    inventory = root / "projected.json"
    inventory.write_text(json.dumps(dict(groups=groups)))
    run(args.writer, "create-indexed", inventory, root / "base.anton")
    metadata = json.loads(run(args.checkpoint, "capture-base-metadata", root / "base.anton",
                              root / "base-metadata", *trees))
    assert (metadata["directories"], metadata["files"]) == (16, 4)
    (root / "artifact.json").write_text(json.dumps(record))
    return record


def identity(path):
    info = path.lstat()
    return dict(dev=info.st_dev, ino=info.st_ino, links=info.st_nlink, mode=stat.S_IMODE(info.st_mode),
                mtime_ns=info.st_mtime_ns, uid=info.st_uid, gid=info.st_gid, size=info.st_size)


def aliases(paths):
    return [[a, b] for a, b in itertools.combinations(range(len(paths)), 2)
            if os.path.samefile(paths[a], paths[b])]


def lock_probe(paths):
    fd, witness = (path.open("rb") for path in paths[:2])
    with fd, witness:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(witness, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            return dict(independent=False, errno=exc.errno)
        except OSError as exc:
            return dict(independent=None, errno=exc.errno)
        return dict(independent=True)


def sample(paths):
    return dict(stats=[identity(path) for path in paths], cross_tree_samefile=aliases(paths),
                cross_tree_lock=lock_probe(paths))


def exercise(arm, paths, artifact):
    library = artifact["sha256"]
    before = sample(paths)
    assert [digest(path) for path in paths] == [library] * 4
    first, sibling = paths[:2]
    local = first.with_name("local-hardlink")
    dirs_before = [identity(path.parent) for path in paths]
    with first.open("rb") as reader, sibling.open("rb") as second:
        with mmap.mmap(reader.fileno(), 0, mmap.MAP_SHARED, mmap.PROT_READ) as observed:
            with mmap.mmap(second.fileno(), 0, mmap.MAP_SHARED, mmap.PROT_READ) as other:
                old = observed[0]
                before_fd = os.fstat(reader.fileno())
                os.link(first, local)
                link_before_write = dict(first=identity(first), alias=identity(local),
                                         samefile=os.path.samefile(first, local))
                first_after_link = identity(first)
                with local.open("r+b") as writer, mmap.mmap(writer.fileno(), 0, mmap.MAP_SHARED,
                                                            mmap.PROT_READ | mmap.PROT_WRITE) as edit:
                    edit[0] = old ^ 1
                    edit.flush()
                    os.fsync(writer.fileno())
                assert first.read_bytes()[0] == old ^ 1
                assert local.read_bytes()[0] == old ^ 1
                assert other[0] == old and os.pread(second.fileno(), 1, 0) == bytes([old])
                after_fd = os.fstat(reader.fileno())
                same_fd_id = (before_fd.st_dev, before_fd.st_ino) == (after_fd.st_dev, after_fd.st_ino)
                reads = dict(original_byte=old, edited_byte=old ^ 1, prior_mmap_byte=observed[0],
                             prior_fd_byte=os.pread(reader.fileno(), 1, 0)[0],
                             sibling_mmap_byte=other[0], prior_fd_identity_stable=same_fd_id,
                             same_as_native=(observed[0] == old ^ 1 and
                                             os.pread(reader.fileno(), 1, 0) == bytes([old ^ 1])))
    assert [digest(path) for path in paths[1:]] == [library] * 3
    first.parent.chmod(0o750)
    os.utime(first.parent, ns=(STAMP + 101, STAMP + 101))
    dirs_after = [identity(path.parent) for path in paths]
    assert dirs_before[1:] == dirs_after[1:]
    assert (dirs_after[0]["mode"], dirs_after[0]["mtime_ns"]) == (0o750, STAMP + 101)
    link_after_write = dict(first=identity(first), alias=identity(local), samefile=os.path.samefile(first, local))
    assert all(not path.with_name(local.name).exists() for path in paths[1:])
    hashes = [digest(path) for path in paths]
    assert digest(local) == hashes[0] != library
    result = dict(arm=arm, before=before, after=sample(paths), prior_open_views=reads,
                  first_after_link=first_after_link, dirs_before=dirs_before, dirs_after=dirs_after,
                  hashes_after=hashes, links=dict(before_write=link_before_write, after_write=link_after_write),
                  sibling_changes=0)
    return result


def attach(stack, root, lower, use_canonical, xino, index_enabled=False):
    paths, effective = [], []
    for index in range(4):
        view, upper, work = (root / f"{name}-{index}" for name in ("view", "upper", "work"))
        for path in (view, upper, work):
            path.mkdir(exist_ok=True)
        source = lower / f"tree-{0 if use_canonical else index:02}/target"
        index_flag = "on" if index_enabled else "off"
        options = f"lowerdir={source},upperdir={upper},workdir={work},userxattr,index={index_flag}"
        if xino:
            options += ",xino=on"
        run("mount", "-t", "overlay", "overlay", "-o", options, view)
        stack.callback(run, "umount", view)
        paths.append(view / REL.relative_to("target"))
        line = next(line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                    if line.split(" ")[4] == str(view))
        recorded = line.split(" - ", 1)[1].split(" ", 2)[2]
        effective.append([flag for flag in recorded.split(",") if flag.startswith(("xino", "index", "userxattr"))])
    return paths, effective


def trial(root, args):
    artifact = json.loads((root / "artifact.json").read_text())
    seeds = [root / f"source-{index}" / REL for index in range(4)]
    native = exercise("native", seeds, artifact)
    assert native["prior_open_views"]["same_as_native"]
    assert native["before"]["cross_tree_samefile"] == [] and native["before"]["cross_tree_lock"]["independent"]
    run(args.checkpoint, "pack-metadata", root / "base.anton", root, root / "empty.json", root / "empty.side")
    results = [native]
    for use_canonical, xino in itertools.product((False, True), repeat=2):
        label = ("canonical" if use_canonical else "distinct") + ("-xino" if xino else "-default")
        store = root / label
        store.mkdir()
        with mount_lower(root, args.mount, root / "empty.side", label) as lower, ExitStack() as overlays:
            lower_paths = [lower / f"tree-{index:02}" / REL for index in range(4)]
            assert [digest(path) for path in lower_paths] == [artifact["sha256"]] * 4
            init = [identity(path) for path in lower_paths]
            assert all({key: info[key] for key in ("size", "mode", "mtime_ns", "uid", "gid")} ==
                       {"size": artifact["bytes"], "mode": 0o640, "mtime_ns": STAMP,
                        "uid": os.geteuid(), "gid": os.getegid()}
                       for info in init)
            projected = [lower / f"tree-{index:02}/target" for index in range(4)]
            observed_membership = [{path.relative_to(top).as_posix() for path in top.rglob("*")}
                                   for top in projected]
            assert all(set_ == observed_membership[0] for set_ in observed_membership)
            for name in observed_membership[0]:
                attrs = [{k: v for k, v in identity(top / name).items() if k not in ("dev", "ino")}
                         for top in projected]
                assert all(row == attrs[0] for row in attrs), name
            actual = [lower_paths[0]] * 4 if use_canonical else lower_paths
            provenance = [identity(path) for path in actual]
            paths, effective = attach(overlays, store, lower, use_canonical, xino)
            result = exercise(label, paths, artifact)
            result.update(lower_stats=provenance, effective_mount_flags=effective,
                          exact_projection_bytes_and_attrs=True)
            assert [digest(path) for path in lower_paths] == [artifact["sha256"]] * 4
        assert (store / "upper-0" / REL.relative_to("target")).is_file()
        assert not any(p.is_file() for n in range(1, 4) for p in (store / f"upper-{n}").rglob("*"))
        with mount_lower(root, args.mount, root / "empty.side", label + "-reopen") as lower, ExitStack() as overlays:
            paths, _ = attach(overlays, store, lower, use_canonical, xino)
            assert [digest(path) for path in paths] == result["hashes_after"]
            link = paths[0].with_name("local-hardlink")
            assert digest(link) == result["hashes_after"][0]
            result["links"]["reopened"] = dict(first=identity(paths[0]), alias=identity(link),
                                               samefile=os.path.samefile(paths[0], link))
            attrs = [identity(path.parent) for path in paths]
            fields = ("mode", "mtime_ns", "uid", "gid")
            assert all(all(after[field] == old[field] for field in fields)
                       for after, old in zip(attrs, result["dirs_after"]))
            result["reopened"] = sample(paths)
            result["reopen_retained_payload_and_metadata"] = True
        results.append(result)
    assert not os.path.ismount(root / "lower")
    with mount_lower(root, args.mount, root / "empty.side", "index-check") as lower, ExitStack() as overlays:
        indexed = root / "canonical-xino-index"
        indexed.mkdir()
        try:
            paths, flags = attach(overlays, indexed, lower, True, True, index_enabled=True)
        except RuntimeError as error:
            index_probe = dict(mounted=False, diagnostic=str(error).replace(str(root), "<scratch>"))
        else:
            index_probe = dict(mounted=True, flags=flags, observations=exercise(indexed.name, paths, artifact))
    viable = [row["arm"] for row in results if row["arm"].startswith("canonical")
              and not row["before"]["cross_tree_samefile"] and row["before"]["cross_tree_lock"]["independent"]
              and row["prior_open_views"]["same_as_native"]
              and all(v["samefile"] and v["first"]["links"] == v["alias"]["links"] == 2
                      for v in row["links"].values())]
    assert not viable, viable
    if index_probe["mounted"]:
        indexed_arm = index_probe["observations"]
        assert not (indexed_arm["prior_open_views"]["same_as_native"]
                    and indexed_arm["links"]["after_write"]["samefile"])
    return dict(arms=results, eligible_ordinary_canonical_arms=viable, index_probe=index_probe,
                compiler_trials="not run, native parity unmet",
                mounts_closed=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "checkpoint", "mount", "scratch", "output"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    for name in ("archive", "inventory"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve())
    parser.add_argument("--working", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.working:
        print(json.dumps(trial(args.working, args)))
        return
    assert not args.output.exists()
    with tempfile.TemporaryDirectory(prefix="canonical-", dir=args.scratch) as scratch:
        root = Path(scratch)
        artifact = projection(root, args)
        (root / "empty.json").write_text("[]")
        result = json.loads(run("unshare", "-Urnm", "--propagation", "private", "--",
                                sys.executable, "-B", __file__, *sys.argv[1:], "--working", root))
    result.update(state="complete", kernel=os.uname().release,
                  artifact_kind="recorded_rust_library" if args.archive else "synthetic",
                  artifact_sha256=artifact["sha256"], artifact_bytes=artifact["bytes"],
                  scratch_removed=not root.exists(),
                  runner_sha256=digest(Path(__file__)),
                  tool_sha256={key: digest(getattr(args, key)) for key in ("writer", "checkpoint", "mount")})
    if args.archive:
        result["archive_sha256"] = digest(args.archive)
    if args.inventory:
        inventory = json.loads(args.inventory.read_text())["groups"]
        signatures = {tuple(sorted((name, item["bytes"], item["sha256"])
                                   for name, item in group["files"].items())) for group in inventory}
        result.update(recorded_worktrees=len(inventory), distinct_complete_byte_projections=len(signatures),
                      distinct_complete_path_sets=len({tuple(sorted(group["files"])) for group in inventory}))
    with args.output.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
