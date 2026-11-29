"""Check an open mapping and hardlinks during ordinary native Btrfs maintenance."""
import argparse
import hashlib
import json
import mmap
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from linux_bench import unique_extent_bytes


def check(binary, root):
    env = dict(HOME=str(root), PATH=os.defpath, STRATA_HOME=str(root / "state"),
               LANG="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def run(*args):
        return subprocess.check_output(args, env=env, stderr=subprocess.PIPE)

    source, tree = root / "repo", root / "work" / "linked"
    run("git", "init", "-q", source)
    original = random.Random(49562).randbytes(256 * 1024)
    for name in ["mapped", "already-linked"]:
        (source / name).write_bytes(original)
    run("git", "-C", source, "add", ".")
    run("git", "-C", source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "fixture")
    run("git", "-C", source, "worktree", "add", "-q", "--detach", tree)
    run(binary, "watch", root)
    mapped = tree / "mapped"
    prior_alias = root / "prior-alias"
    os.link(tree / "already-linked", prior_alias)
    before = unique_extent_bytes([source / "mapped", mapped])
    with mapped.open("r+b") as fd, mmap.mmap(fd.fileno(), 0, flags=mmap.MAP_SHARED,
                                              prot=mmap.PROT_READ) as view:
        assert view[:] == original
        inode = os.fstat(fd.fileno()).st_ino
        report = json.loads(run(binary, "maintain"))
        after = unique_extent_bytes([source / "mapped", mapped])
        assert report["status"] == "complete" and report["bytes_accepted"] == len(original)
        assert before == 2 * len(original) and after == len(original)
        assert inode == mapped.stat().st_ino and view[:] == original
        alias = root / "new-alias"
        os.link(mapped, alias)
        with alias.open("r+b") as writer:
            os.pwrite(writer.fileno(), b"edit", 1024)
        assert os.pread(fd.fileno(), 4, 1024) == b"edit" and view[1024:1028] == b"edit"
        assert alias.stat().st_ino == inode and (source / "mapped").read_bytes() == original
        with prior_alias.open("r+b") as writer:
            os.pwrite(writer.fileno(), b"next", 0)
        assert (tree / "already-linked").read_bytes()[:4] == b"next"
        assert (source / "already-linked").read_bytes() == original
    assert run("git", "-C", source, "status", "--porcelain") == b""
    assert run("git", "-C", tree, "status", "--porcelain").splitlines() == [
        b" M already-linked", b" M mapped"]
    return dict(binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(), worker=report,
                bytes_before=before, bytes_after=after, mapping_observed_hardlink_write=True,
                both_hardlink_orders_preserved=True, source_checkout_clean=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("scratch", type=Path)
    a = p.parse_args()
    with tempfile.TemporaryDirectory(dir=a.scratch.resolve()) as tmp:
        print(json.dumps(check(a.binary.resolve(strict=True), Path(tmp)), indent=2))
