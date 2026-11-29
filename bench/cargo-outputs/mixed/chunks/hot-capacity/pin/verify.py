"""Run anonymous native pin, fallback, and COW checks in new Linux namespaces."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
demo = runpy.run_path(str(HERE.parents[1] / "demo/demo.py"))
compare = demo["compare"]
mount_lower = demo["mount_lower"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def attributes(path):
    info = path.stat()
    seconds, ns = divmod(info.st_mtime_ns, 1_000_000_000)
    return dict(mode=stat.S_IMODE(info.st_mode), uid=info.st_uid, gid=info.st_gid,
                mtime_seconds=seconds, mtime_nanoseconds=ns)


def attempt(args, lower, manifest, dest):
    return subprocess.run([args.pin, lower, manifest, dest], capture_output=True, text=True, timeout=30)


def reject(args, lower, manifest, dest, expected):
    result = attempt(args, lower, manifest, dest)
    assert result.returncode and expected in result.stderr, result.stderr
    return result.stderr.splitlines()[0]


def encode(path, rows):
    path.write_text(json.dumps(dict(files=rows)) + "\n")
    return path


def base_fixture(args, root):
    tools = root / "tools"
    tools.mkdir()
    (tools / "pack-base").symlink_to(args.packer)
    demo["prepare"](root, tools)


def fixture(args, root):
    groups = json.loads((root / "inventory.json").read_text())["groups"]
    archive = root / "base.anton"
    relative = demo["RESIZED"]
    originals = [Path(group["root"]) / relative for group in groups]
    stage = root / "staging"
    side = root / "modern.side"
    edit = stage / "upper-00" / relative.relative_to("target")
    edit.parent.mkdir(parents=True)
    (stage / "upper-01").mkdir()
    edit.write_bytes(originals[1].read_bytes())
    edit.chmod(0o640)
    os.utime(edit, ns=(1_700_000_000_123_456_789,) * 2)
    changes = root / "changes.json"
    changes.write_text(json.dumps([dict(path=f"tree-00/{relative}", before=digest(originals[0]),
                                      after=digest(edit), bytes=originals[0].stat().st_size,
                                      after_bytes=edit.stat().st_size)]))
    packed = json.loads(compare.command(args.tool, "pack-metadata", archive, stage, changes, side))
    assert packed["peer_files"] == 1 and packed["sidecar_version"] == 5
    pins = [dict(path=f"tree-{index:02}/{relative}", sha256=digest(path),
                 size=path.stat().st_size, metadata=attributes(path))
            for index, path in enumerate((edit, originals[1]))]
    assert pins[0]["metadata"] != pins[1]["metadata"]
    return archive, side, groups, relative, pins, packed


def run(args, native, lab):
    filesystem = lambda path: compare.command("findmnt", "--target", path, "--noheadings", "--output", "FSTYPE")
    assert filesystem(native) == "btrfs" and filesystem(lab) == "ext4"
    archive, side, groups, relative, rows, packed = fixture(args, lab)
    lower = lab / "lower"
    lower.mkdir()
    endpoint = lab / "stats.sock"
    manifest = encode(lab / "pins.json", rows)
    dest = native / "layers"
    with mount_lower(compare, args.mount, archive, side, lower, endpoint,
                     extra_args=("--base-metadata", lab / "base-metadata")):
        wrong_version = [rows[0], rows[1] | {"sha256": "0" * 64}]
        wrong_stamp = [rows[0], rows[1] | {"metadata": rows[1]["metadata"] | {"mode": 0o600}}]
        traversal = [rows[0], rows[1] | {"path": "tree-01/target/../target/lib.rs"}]
        failures = {}
        for key, amended, message in (("wrong_version", wrong_version, "selected path SHA-256 differs"),
                                      ("wrong_metadata", wrong_stamp, "selected path size or attributes differ"),
                                      ("traversal", traversal, "invalid artifact path")):
            bad = encode(lab / f"{key}.json", amended)
            failures[key] = reject(args, lower, bad, dest, message)
            assert not dest.exists() and not list(native.glob(".anton-pin-*"))
        failures["non_fuse"] = reject(args, lab, manifest, dest, "expected a FUSE root")
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(attempt, args, lower, manifest, dest) for _ in range(2)]
            contenders = [job.result() for job in jobs]
        assert sorted(result.returncode for result in contenders) == [0, 1]
        command = json.loads(next(result.stdout for result in contenders if result.returncode == 0))
        assert [file["reflink"] for file in command["files"]] == [False, True]
        assert command["manifest_sha256"] == digest(manifest) and command["trees"] == 2
        assert not list(native.glob(".anton-pin-*"))
        failures["existing_destination"] = reject(args, lower, manifest, dest, "destination already exists")

        fallback = lab / "ext4-layers"
        copied = attempt(args, lower, manifest, fallback)
        assert copied.returncode == 0, copied.stderr
        copy_result = json.loads(copied.stdout)
        assert [file["reflink"] for file in copy_result["files"]] == [False, False]

        tail = relative.relative_to("target")
        staged = [dest / f"upper-{index:02}" / tail for index in range(2)]
        fallback_paths = [fallback / f"upper-{index:02}" / tail for index in range(2)]
        for candidate in (staged, fallback_paths):
            assert candidate[0].stat().st_ino != candidate[1].stat().st_ino
            assert all(path.stat().st_nlink == 1 and digest(path) == item["sha256"]
                       and attributes(path) == item["metadata"] and os.listxattr(path) == []
                       for path, item in zip(candidate, rows))
        shared = [line.split(":")[-1].strip() for line in compare.command(
            "filefrag", "-v", "-s", *staged).splitlines() if "shared" in line]
        assert len(shared) >= 2, shared

        trees = compare.make_trees(native, groups)
        all_expected = {}
        for path in sorted(lower.rglob("*")):
            suffix = path.relative_to(lower)
            if path.is_file():
                all_expected[suffix] = (path.stat().st_size, digest(path), attributes(path))
        with compare.connect(dest, trees, lower):
            for suffix, expected in all_expected.items():
                tree, relative_to_tree = str(suffix).split("/", 1)
                merged = native / tree / relative_to_tree
                assert (merged.stat().st_size, digest(merged), attributes(merged)) == expected
                assert os.listxattr(merged) == []
            for row in rows:
                for parent in Path(row["path"]).parents:
                    if len(parent.parts) >= 2:
                        assert attributes(native / parent) == attributes(lower / parent)
            merged_paths = [native / row["path"] for row in rows]
            changed = []
            for index, merged in enumerate(merged_paths):
                sibling = merged_paths[1 - index]
                sibling_digest = digest(sibling)
                with merged.open("r+b") as out:
                    offset = index * 4096
                    out.seek(offset)
                    old = out.read(1)
                    out.seek(offset)
                    out.write(bytes([old[0] ^ 1]))
                    out.flush()
                    os.fsync(out.fileno())
                new_hash = digest(merged)
                assert new_hash != rows[index]["sha256"]
                assert digest(sibling) == sibling_digest
                assert digest(lower / rows[index]["path"]) == rows[index]["sha256"]
                changed.append(new_hash)
            for tree in trees:
                assert compare.command("git", "-C", tree, "status", "--porcelain=v1") == ""
        with compare.connect(dest, trees, lower):
            assert [digest(path) for path in merged_paths] == changed
        assert all(not os.path.ismount(tree / "target") for tree in trees)
    assert not os.path.ismount(lower)
    endpoint.unlink(missing_ok=True)
    with mount_lower(compare, args.mount, archive, side, lower, endpoint):
        legacy = [rows[1] | {"metadata": attributes(lower / rows[1]["path"])}]
        failures["unverified_xattrs"] = reject(args, lower, encode(lab / "legacy.json", legacy),
                                                native / "legacy", "cannot verify empty xattrs")
        assert not (native / "legacy").exists() and not list(native.glob(".anton-pin-*"))
    return dict(checkpoint=packed, btrfs=command, ext4_fallback=copy_result, native_extent_flags=shared,
                failures=failures, contention_winners=1, verified_merged_paths=len(all_expected),
                independent_cow_writes=2, cow_sha256=changed, reopened_cow_paths=2, mounts_closed=True,
                inputs_sha256=dict(archive=digest(archive), checkpoint=digest(side),
                                   base_metadata=digest(lab / "base-metadata")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pin", "packer", "tool", "mount", "ext4-scratch", "btrfs-scratch", "output"):
        parser.add_argument("--" + name, required=True, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    current = os.readlink("/proc/self/ns/mnt")
    parent = os.getenv("ANTON_PIN_PARENT")
    assert not args.output.exists()
    if parent is not None:
        assert parent != current
        lab = Path(os.environ["ANTON_PIN_LAB"])
        with tempfile.TemporaryDirectory(prefix="pin-btrfs-", dir=args.btrfs_scratch) as native:
            report = run(args, Path(native), lab)
        assert not Path(native).exists()
        (lab / "report.json").write_text(json.dumps(report))
        return

    with tempfile.TemporaryDirectory(prefix="pin-fuse-", dir=args.ext4_scratch) as fuse:
        lab = Path(fuse)
        base_fixture(args, lab)
        env = os.environ | {"ANTON_PIN_PARENT": current, "ANTON_PIN_LAB": fuse}
        subprocess.run(["unshare", "-Urnm", "--propagation", "private", "--",
                        sys.executable, "-B", *sys.argv], env=env, check=True, timeout=120)
        report = json.loads((lab / "report.json").read_text())
    assert not Path(fuse).exists()
    report.update(state="complete", scratch_removed=True, kernel=os.uname().release,
                  binary_sha256={key: digest(getattr(args, key)) for key in ("pin", "packer", "tool", "mount")})
    with args.output.open("x") as output:
        json.dump(report, output, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
