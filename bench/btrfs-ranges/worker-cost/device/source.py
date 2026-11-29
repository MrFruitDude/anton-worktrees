"""Run isolated Btrfs worker pairs on the exact public T3 source corpus."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import sys
import tarfile
import time
from unittest.mock import patch

import run as harness
from run import ROOT, background, device, sha

ARCHIVE_SHA = "d1818d3def42cad7f5086ea7735af937bbbf89a161a408faea3bb8cd142ea789"
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
FILES = 6001


def trial(pair, arm):
    binary = Path("/usr/bin/strata-worktrees" if arm == "strata" else "/usr/bin/rc5")
    repo, work = ROOT / "repo", ROOT / "linked"
    repo.mkdir()
    with tarfile.open("/source.tgz") as archive:
        archive.extractall(repo, filter="data")

    def git(path, *args):
        return background.check("/usr/bin/git", "-C", path, *args)

    def stamp(path):
        return sha(path), stat.S_IMODE(path.stat().st_mode)

    git(repo, "init", "-qb", "main")
    git(repo, "add", "-f", ".")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "T3")
    assert git(repo, "rev-parse", "HEAD^{tree}").strip() == TREE
    names = [name for name in git(repo, "ls-files", "-z").split("\0") if name]
    assert len(names) == FILES
    expected_source = {name: stamp(repo / name) for name in names}
    expected_linked = expected_source.copy()
    changed = [name for name in names if name.endswith(".ts")][:2]
    assert len(changed) == 2
    git(repo, "worktree", "add", "-q", "--detach", work)
    for name in changed:
        with (work / name).open("ab") as stream:
            stream.write(b"\n// worker cost fixture\n")
        expected_linked[name] = stamp(work / name)
    git(work, "add", "--", changed[0])
    untracked = work / "local.tmp"
    untracked.write_text("private")
    expected_status = git(work, "status", "--porcelain=v1", "-z")
    expected_index = git(work, "ls-files", "--stage", "-z")
    assert sorted(entry[:2] for entry in expected_status.split("\0") if entry) == [" M", "??", "M "]
    background.check(binary, "register", repo)
    device.flush(ROOT, True)

    def sample():
        return device.linux_stats(Path("/sys/block/vdb/stat").read_text())

    control = background.pilot_control(sample)
    passes = []
    for _ in range(16):
        blocks_before = sample()
        cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
        started = time.monotonic_ns()
        raw = background.check("nice", "-n", "15", "ionice", "-c", "3", binary, "maintain")
        command_ended = time.monotonic_ns()
        cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
        device.flush(ROOT, True)
        flushed = time.monotonic_ns()
        blocks_after = sample()
        report = json.loads(raw)
        assert report["status"] in {"limited", "complete", "idle"} and report["worktrees"] == 2
        passes.append(dict(report=report, wall_ns=command_ended-started, wall_with_flush_ns=flushed-started,
                           child_user_seconds=cpu_after.ru_utime-cpu_before.ru_utime,
                           child_system_seconds=cpu_after.ru_stime-cpu_before.ru_stime,
                           block_start=blocks_before, block_end=blocks_after,
                           block_io=device.delta(blocks_before, blocks_after)))
        if report["status"] == "idle":
            break
    assert passes[-1]["report"]["status"] == "idle"
    assert any(p["report"]["bytes_accepted"] for p in passes)
    assert expected_status == git(work, "status", "--porcelain=v1", "-z")
    assert expected_index == git(work, "ls-files", "--stage", "-z")
    assert untracked.read_text() == "private" and not git(repo, "status", "--porcelain")
    checksums = []
    for tree, expected in ((repo, expected_source), (work, expected_linked)):
        digest = hashlib.sha256()
        for name in names:
            observed = stamp(tree / name)
            assert observed == expected[name], name
            digest.update(os.fsencode(name) + b"\0" + bytes.fromhex(observed[0]))
            digest.update(observed[1].to_bytes(2, "little"))
        checksums.append(digest.hexdigest())
    return dict(pair=pair, arm=arm, binary_sha256=sha(binary), source_tree=TREE, files=FILES,
                source_bytes=sum((repo / name).stat().st_size for name in names),
                edits=changed, checkout_sha256=checksums, counter_control=control,
                git_status_sha256=hashlib.sha256(os.fsencode(expected_status)).hexdigest(),
                index_sha256=hashlib.sha256(os.fsencode(expected_index)).hexdigest(),
                phases=passes)


def host():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--archive", type=Path, required=True)
    args, forwarded = parser.parse_known_args()
    archive = args.archive.resolve(strict=True)
    assert sha(archive) == ARCHIVE_SHA
    create_disk, metadata, validate = device.create_disk, device.metadata, device.validate

    def stage(path, size, *mkfs):
        if path.name == "root.ext4":
            root = Path(mkfs[-1])
            shutil.copy2(archive, root / "source.tgz")
            shutil.copy2(__file__, root / "bench/source.py")
            (root / "init").write_text("#!/bin/sh\nexec /usr/bin/python3 /bench/source.py --guest\n")
        create_disk(path, size, *mkfs)

    def describe(args, method):
        result = metadata(args, method)
        result["fixture"].update(files=FILES, bytes=None, worktrees=1, archive_sha256=ARCHIVE_SHA, tree=TREE)
        return result

    def verify(result):
        validate(result)
        for pair in range(len(harness.ORDERS)):
            a, b = [row for row in result["runs"] if row["pair"] == pair]
            for field in ("source_tree", "files", "source_bytes", "index_sha256", "git_status_sha256"):
                assert a[field] == b[field]

    with (patch.object(device, "create_disk", stage),
          patch.object(device, "metadata", describe),
          patch.object(device, "validate", verify),
          patch.object(sys, "argv", [sys.argv[0], *forwarded])):
        harness.host()


if __name__ == "__main__":
    if sys.argv[1:] == ["--guest"]:
        harness.guest(__file__)
    elif sys.argv[1:] == ["--trial"]:
        assert os.getuid() == 1000 and Path("/strata-bench-vm").is_file()
        config = dict(item.split("=", 1) for item in Path("/proc/cmdline").read_text().split() if "=" in item)
        print(json.dumps(trial(int(config["strata_pair"]), config["strata_arm"])))
    else:
        host()
