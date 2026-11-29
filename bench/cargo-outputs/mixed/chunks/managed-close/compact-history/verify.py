"""Verify independent compact rollback generations and physical ext4 allocation."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parents[1]
APP = runpy.run_path(str(CHUNKS / "managed-close" / "t3-terminal" / "verify.py"))
QUAL = APP["QUAL"]
run, digest, attrs, record = (QUAL[key] for key in ("run", "digest", "attrs", "record"))
COUNT = APP["FILE_COUNT"]
PIN = "c41ea5d"
CONSUMER = 'use zerocopy::IntoBytes; fn main(){println!("{}",[98u8,99].as_bytes()[0]);}\n'


def allocation(root):
    """Sync files and directories and count allocated blocks once per inode."""
    seen = set()
    aliases = 0
    by_kind = {}
    paths = [root]
    for path in paths:
        info = path.lstat()
        relative = path.relative_to(root)
        if stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode):
            flags = os.O_RDONLY | os.O_NOFOLLOW
            if stat.S_ISDIR(info.st_mode):
                flags |= os.O_DIRECTORY
                paths.extend(path.iterdir())
            fd = os.open(path, flags)
            try:
                os.fsync(fd)
                info = os.fstat(fd)
            finally:
                os.close(fd)
        else:
            assert stat.S_ISLNK(info.st_mode), relative
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            aliases += 1
            continue
        seen.add(identity)
        if stat.S_ISDIR(info.st_mode):
            kind = "directories"
        elif relative.name == "base.anton":
            kind = "base_archive"
        elif relative.name == "base-meta":
            kind = "base_metadata"
        elif relative.name in ("checkpoint", "seed.side") or relative.parts[0] == "objects":
            kind = "checkpoint_sidecars"
        elif relative.name in ("reopen.json", "reopen.sha256"):
            kind = "generation_receipts"
        elif "profiles" in relative.parts:
            kind = "cache_profiles"
        elif any(name.startswith("upper-") for name in relative.parts):
            kind = "native_upper_files"
        elif "target" in relative.parts:
            kind = "native_artifact_files"
        else:
            kind = "git_and_other_metadata"
        row = by_kind.setdefault(kind, dict(bytes=0, inodes=0))
        row["bytes"] += info.st_blocks * 512
        row["inodes"] += 1
    return dict(allocated_bytes=sum(row["bytes"] for row in by_kind.values()),
                hardlink_aliases=aliases, breakdown=dict(sorted(by_kind.items())))


def changed(path, change):
    with path.open("r+b") as handle:
        header = handle.read(68)
        assert header[:8] == b"!<arch>\n" and header[66:68] == b"`\n"
        handle.seek(16)
        handle.write(change["timestamp"].encode().ljust(12))
        handle.flush()
        os.fsync(handle.fileno())
    expect = change["new"]
    path.chmod(expect["mode"])
    os.utime(path, ns=(expect["mtime_ns"],) * 2)
    assert record(path) == expect


def setup_workspace(path):
    path.mkdir()
    return APP["CAPACITY"].make_trees(path, range(COUNT))


def make_dirs(target, expected):
    target.mkdir(parents=True, exist_ok=True)
    for name, value in sorted(expected.items(), key=lambda pair: len(Path(pair[0]).parts), reverse=True):
        path = target / name
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(value["mode"])
        os.utime(path, ns=(value["mtime_ns"],) * 2)


def create_native(source, root, relative, target_dirs, edits, versions):
    trees = setup_workspace(root)
    all_allocations = {}
    for tag, state, selected in versions:
        if tag == "latest":
            target = trees
        else:
            cache = root / "rollbacks" / tag
            cache.mkdir(parents=True)
            target = [cache / f"tree-{i:02}" for i in range(COUNT)]
        for i, tree in enumerate(target):
            original = source / "base" / f"tree-{i:02}" / relative
            cached = tree / relative
            cached.parent.mkdir(parents=True, exist_ok=True)
            run("cp", "--reflink=never", "--preserve=mode,timestamps", original, cached)
            if i in selected:
                changed(cached, edits[i])
            assert record(cached) == state[i]
            make_dirs(tree, target_dirs[i])
            assert all(attrs(tree / rel) == value for rel, value in target_dirs[i].items())
        if tag == "latest":
            all_allocations["stock_latest"] = allocation(root)
    all_allocations["stock_three_views"] = allocation(root)
    assert all_allocations["stock_three_views"]["breakdown"]["native_artifact_files"]["inodes"] == 3 * COUNT
    return all_allocations, trees


@contextmanager
def mount(args, runtime, managed, tag, generation=None):
    root, socket = runtime / f"{tag}-lower", runtime / f"{tag}.sock"
    root.mkdir()
    options = ([managed / "base.anton", managed / "seed.side", root, socket,
                "--base-metadata", managed / "base-meta"] if generation is None else
               ["--generation", generation, root, socket])
    started = time.monotonic_ns()
    with (runtime / f"{tag}.log").open("wb") as output:
        process = subprocess.Popen([args.mount, *options, "--no-open"], stdout=output, stderr=output)
        try:
            limit = time.monotonic() + 12
            while not os.path.ismount(root):
                if process.poll() is not None or time.monotonic() > limit:
                    raise RuntimeError((runtime / f"{tag}.log").read_text().replace(str(runtime.parent), "<lab>"))
                time.sleep(0.005)
            assert os.statvfs(root).f_flag & os.ST_RDONLY
            yield root, (time.monotonic_ns() - started) / 1e6
        finally:
            if os.path.ismount(root):
                run("umount", root)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    assert process.returncode == 0 and not os.path.ismount(root)


def verify_tree_state(trees, lower, relative, target_dirs, merged, immutable=None):
    for i, tree in enumerate(trees):
        assert record(tree / relative) == merged[i]
        if immutable is not None:
            assert record(lower / f"tree-{i:02}" / relative) == immutable[i]
        for rel, expected in target_dirs[i].items():
            assert attrs(tree / rel) == expected
            assert attrs(lower / f"tree-{i:02}" / rel) == expected
        assert run("git", "-C", tree, "status", "--porcelain=v1") == ""


def compile_app(args, runtime, tree, relative):
    source, binary = runtime / "consumer.rs", runtime / "consumer"
    if not source.exists():
        source.write_text(CONSUMER)
    assert not binary.exists()
    start = time.monotonic_ns()
    run(args.rustc, "--edition=2021", source, "--extern", f"zerocopy={tree/relative}", "-o", binary)
    compile_ms = (time.monotonic_ns() - start) / 1e6
    process = subprocess.run([binary], check=True, capture_output=True, timeout=10)
    assert process.stdout == b"98\n" and process.stderr == b""
    executable = digest(binary)
    binary.unlink()
    return dict(compile_ms=compile_ms, executable_sha256=executable, stdout="98\n")


def prepare_profile(args, managed, runtime, tree, lower, relative, tag):
    result = compile_app(args, runtime, tree, relative)
    name = managed / "profiles" / f"{tag}.json"
    encoded = run(args.study, "scan", lower / f"tree-{COUNT-1:02}" / "target", tag).encode()
    parsed = json.loads(encoded)
    assert parsed["files_examined"] == len(parsed["files"]) == 1
    assert parsed["generation"] == tag and parsed["files"][0]["spans"]
    name.write_bytes(encoded)
    return result | dict(profile_bytes=len(encoded), profile_files=len(parsed["files"]))


def receipt(args, command, dest, expected):
    encoded = subprocess.check_output([args.packer, *command], timeout=40)
    saved = (dest / "reopen.json").read_bytes()
    data = json.loads(saved)
    assert json.loads(encoded) == data and data["outcome"] == expected
    assert hashlib.sha256(saved).digest() == (dest / "reopen.sha256").read_bytes()
    return data


def compact_receipt(args, managed, target_dirs, tag, checkpoint):
    # Objects remain valid if the old generation directory is retired.
    obj = managed / "objects" / f"{tag}.checkpoint"
    os.link(checkpoint, obj)
    obj.chmod(0o400)
    original = checkpoint.stat()
    same = obj.stat()
    assert (original.st_dev, original.st_ino, original.st_nlink) == (same.st_dev, same.st_ino, 2)
    expected_digest = digest(checkpoint)
    native = managed / f"{tag}-layers"
    native.mkdir(mode=0o700)
    for index in range(COUNT):
        upper = native / f"upper-{index:02}"
        work = native / f"work-{index:02}"
        upper.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        expected = target_dirs[index]["target"]
        upper.chmod(expected["mode"])
        os.utime(upper, ns=(expected["mtime_ns"],) * 2)
        assert attrs(upper) == expected
    output = managed / tag
    data = receipt(args, ["close", managed/"base.anton", obj, native, output,
                         "--base-metadata", managed/"base-meta"], output, "unchanged")
    assert Path(data["checkpoint"]) == obj and Path(data["layers"]) == native
    assert data["capture"]["files"] == 0 and digest(obj) == expected_digest
    return output, data, expected_digest


def active_lock_control(args, runtime, saved):
    output = runtime / "should-not-close"
    refusal = subprocess.run(["unshare", "-m", "--", args.packer, "close-next", saved, output],
                             capture_output=True, text=True, timeout=10)
    assert refusal.returncode == 1 and "layers directory lock" in refusal.stderr
    assert not output.exists()
    return dict(cross_namespace_close_status=refusal.returncode, published=False)


def scoped_remove(lab, path):
    assert path.is_absolute() and path.parent != path
    assert path.resolve().is_relative_to(lab) and lab != path
    assert not os.path.ismount(path)
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def inside(args, lab):
    source, runtime, managed = (lab / part for part in ("source", "runtime", "managed"))
    runtime.mkdir()
    spec = json.loads((source/"fixture.json").read_text())
    relative, initial, edits = (spec[key] for key in ("relative", "attrs", "edits"))
    base = source / "base"
    # Source files and dirs were captured by the host owner, then mapped to uid/gid 0.
    assert (os.geteuid(), os.getegid()) == (0, 0)
    for row in [*initial, *(edit["new"] for edit in edits)]:
        row.update(uid=os.geteuid(), gid=os.getegid())
    target_dirs = [{name: attrs(base/f"tree-{i:02}"/name)
                    for name in ("target", "target/release", "target/release/deps")}
                   for i in range(COUNT)]
    assert len(initial) == COUNT and len(edits) == 2
    first = [edits[0]["new"], *initial[1:]]
    latest = [edits[0]["new"], edits[1]["new"], *initial[2:]]
    versions = (("latest", latest, (0, 1)), ("rollback-first", first, (0,)), ("rollback-second", latest, (0, 1)))
    sizes, stock_trees = create_native(source, lab/"native", relative, target_dirs, edits, versions)
    application = {"native": compile_app(args, runtime, stock_trees[0], relative)}
    tree_dir = managed / "worktrees"
    managed.mkdir()
    trees = setup_workspace(tree_dir)
    (managed/"profiles").mkdir()
    for name in ("base.anton", "base-meta", "seed.side", "original-layers"):
        (source/name).rename(managed/name)
    original = managed / "original-layers"
    g1, g2 = managed / "generation-1", managed / "generation-2"
    with mount(args, runtime, managed, "seed") as (lower, _):
        with QUAL["overlays"](trees, lower, original):
            verify_tree_state(trees, lower, relative, target_dirs, initial, initial)
            changed(trees[0]/relative, edits[0])
            verify_tree_state(trees, lower, relative, target_dirs, first, initial)
    r1 = receipt(args, ["close", managed/"base.anton", managed/"seed.side", original, g1,
                        "--base-metadata", managed/"base-meta"], g1, "checkpointed")
    assert r1["capture"]["files"] == 1
    l1 = Path(r1["layers"])
    with mount(args, runtime, managed, "first", g1) as (lower, _):
        with QUAL["overlays"](trees, lower, l1):
            verify_tree_state(trees, lower, relative, target_dirs, first, first)
            changed(trees[1]/relative, edits[1])
            verify_tree_state(trees, lower, relative, target_dirs, latest, first)
    r2 = receipt(args, ["close-next", g1, g2], g2, "checkpointed")
    assert r2["capture"]["files"] == 1
    l2 = Path(r2["layers"])

    for tag, generation, layers, expected, backing in (
        ("native-rollback-0", None, original, first, initial),
        ("native-rollback-1", g1, l1, latest, first),
        ("latest", g2, l2, latest, latest),
    ):
        with mount(args, runtime, managed, tag, generation) as (lower, _):
            with QUAL["overlays"](trees, lower, layers):
                application[tag] = prepare_profile(args, managed, runtime, trees[-1], lower, relative, tag)
                verify_tree_state(trees, lower, relative, target_dirs, expected, backing)
    sizes["native_rollback_retention"] = allocation(managed)
    assert sizes["native_rollback_retention"]["breakdown"]["native_upper_files"]["inodes"] == 2
    (managed/"objects").mkdir(mode=0o700)
    rollback0, saved0, hash0 = compact_receipt(args, managed, target_dirs, "compact-0", Path(r1["checkpoint"]))
    with mount(args, runtime, managed, "replacement-0-before-retirement", rollback0) as (lower, _):
        with QUAL["overlays"](trees, lower, Path(saved0["layers"])):
            verify_tree_state(trees, lower, relative, target_dirs, first, first)
    # Represent an interruption before the other rollback is prepared. Keep the
    # entire original generation and prove it still independently reopens.
    interruption = {}
    with mount(args, runtime, managed, "interruption-old-rollback0") as (lower, _):
        with QUAL["overlays"](trees, lower, original):
            verify_tree_state(trees, lower, relative, target_dirs, first, initial)
            interruption["original_view_verified"] = COUNT
    assert (original/"upper-00"/Path(relative).relative_to("target")).is_file()
    rollback1, saved1, hash1 = compact_receipt(args, managed, target_dirs, "compact-1", Path(r2["checkpoint"]))
    with mount(args, runtime, managed, "replacement-1-before-retirement", rollback1) as (lower, _):
        with QUAL["overlays"](trees, lower, Path(saved1["layers"])):
            verify_tree_state(trees, lower, relative, target_dirs, latest, latest)
            interruption["active_lease"] = active_lock_control(args, runtime, rollback1)
    sizes["coexist_before_retirement"] = allocation(managed)
    assert sizes["coexist_before_retirement"]["hardlink_aliases"] == 2
    # All three views were verified and unmounted. These paths are owned by
    # this disposable scratch lab and are never supplied by the caller.
    for path in (original, g1, managed/"seed.side"):
        scoped_remove(lab, path)
    assert digest(Path(saved0["checkpoint"])) == hash0 and digest(Path(saved1["checkpoint"])) == hash1
    assert Path(saved0["checkpoint"]).stat().st_nlink == 1
    assert Path(saved1["checkpoint"]).stat().st_nlink == 2
    for tag, generation, layers, expected in (
        ("compact-0", rollback0, Path(saved0["layers"]), first),
        ("compact-1", rollback1, Path(saved1["layers"]), latest),
        ("latest-after-retirement", g2, l2, latest),
    ):
        with mount(args, runtime, managed, tag, generation) as (lower, _):
            with QUAL["overlays"](trees, lower, layers):
                application[tag] = compile_app(args, runtime, trees[0], relative)
                verify_tree_state(trees, lower, relative, target_dirs, expected, expected)
    sizes["compact_rollback_retention"] = allocation(managed)
    assert "native_upper_files" not in sizes["compact_rollback_retention"]["breakdown"]
    assert sizes["compact_rollback_retention"]["hardlink_aliases"] == 1
    assert sizes["compact_rollback_retention"]["breakdown"]["cache_profiles"]["inodes"] == 3

    # Latest and compact rollback 1 share the same immutable checkpoint inode.
    # Keep both live with independent overlay paths while making one more edit.
    other = setup_workspace(lab/"concurrent-worktrees")
    data = (base/"tree-00"/relative).read_bytes()
    timestamp = "1700000199"
    expected_new = hashlib.sha256(data[:16] + timestamp.encode().ljust(12) + data[28:]).hexdigest()
    independent = latest[0] | dict(sha256=expected_new, mode=0o644, mtime_ns=APP["STAMP"]+299999)
    rollback_after = [independent, *latest[1:]]
    with mount(args, runtime, managed, "concurrent-latest", g2) as (current, _):
        with mount(args, runtime, managed, "concurrent-rollback", rollback1) as (rollback, _):
            with QUAL["overlays"](trees, current, l2), QUAL["overlays"](other, rollback, Path(saved1["layers"])):
                changed(other[0]/relative, dict(timestamp=timestamp, new=independent))
                verify_tree_state(other, rollback, relative, target_dirs, rollback_after, latest)
                verify_tree_state(trees, current, relative, target_dirs, latest, latest)
                application["rollback-independent-write"] = compile_app(args, runtime, other[0], relative)
    with mount(args, runtime, managed, "rollback-after-write", rollback1) as (lower, _):
        with QUAL["overlays"](other, lower, Path(saved1["layers"])):
            verify_tree_state(other, lower, relative, target_dirs, rollback_after, latest)
    with mount(args, runtime, managed, "other-rollback-after-write", rollback0) as (lower, _):
        with QUAL["overlays"](trees, lower, Path(saved0["layers"])):
            verify_tree_state(trees, lower, relative, target_dirs, first, first)
    sizes["compact_after_private_rollback_write"] = allocation(managed)
    assert sizes["compact_after_private_rollback_write"]["breakdown"]["native_upper_files"]["inodes"] == 1
    assert len({entry["executable_sha256"] for entry in application.values()}) == 1
    assert digest(Path(saved1["checkpoint"])) == hash1 and digest(l2.parent/"checkpoint") == hash1
    return dict(state="complete", physical=sizes, app=application, interruption=interruption,
                independent_write=dict(shared_checkpoint_inode=True, distinct_writable_roots=True,
                                       rollback_reopen_verified=True, latest_unchanged=True,
                                       sibling_tree_unchanged=True, other_rollback_unchanged=True),
                archive_bytes=(managed/"base.anton").stat().st_size,
                checkpoint_logical_bytes=[Path(saved0["checkpoint"]).stat().st_size,
                                          Path(saved1["checkpoint"]).stat().st_size],
                only_disposable_native_sources_retired=True,
                view_records=dict(files=COUNT, directories=3*COUNT, managed_views_retained=3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("writer", "packer", "mount", "study", "rustc", "inventory", "scratch", "output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    for name, value in vars(args).items():
        if value is not None:
            setattr(args, name, value.resolve(strict=name != "output"))
    if args.inside:
        assert os.readlink("/proc/self/ns/mnt") != os.environ["ANTON_ROLLBACK_PARENT_NS"]
        print(json.dumps(inside(args, args.inside)), flush=True)
        return
    assert not args.output.exists()
    assert run("findmnt", "-T", args.scratch, "-n", "-o", "FSTYPE") == "ext4"
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    env = os.environ | {"ANTON_ROLLBACK_PARENT_NS": os.readlink("/proc/self/ns/mnt")}
    setup = {}
    with tempfile.TemporaryDirectory(prefix="cr-", dir=args.scratch) as content:
        lab = Path(content)
        stage = lab/"source"
        stage.mkdir()
        APP["prepare"](args, stage, setup)
        verified = subprocess.check_output(
            ["unshare", "-Urnm", "--propagation", "private", "--", sys.executable, "-B", *sys.argv,
             "--inside", str(lab)], env=env, text=True, timeout=240,
        )
        report = json.loads(verified)
    assert not lab.exists()
    report.update(setup=setup, frozen_source=PIN, kernel=os.uname().release, filesystem="ext4",
                  scratch_removed=True, runner_sha256=digest(Path(__file__)),
                  tool_sha256={name:digest(getattr(args,name))
                               for name in ("writer", "packer", "mount", "study", "rustc", "inventory")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
