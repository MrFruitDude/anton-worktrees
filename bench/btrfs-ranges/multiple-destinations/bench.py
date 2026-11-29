"""Compare Linux single- and multi-destination range sharing on ordinary worktrees."""

import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import tempfile
import time

from worktree_io import extents, union_bytes


def trial(root, command, width):
    home = root / "home"
    home.mkdir()
    env = dict(
        HOME=str(home),
        PATH=os.environ["PATH"],
        LANG="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_OPTIONAL_LOCKS="0",
    )
    src = root / "src"

    def git(cwd, *args):
        return subprocess.check_output(
            ["git", "-C", cwd, *args], env=env, stderr=subprocess.PIPE
        )

    git(root, "init", "-q", "-b", "main", src)
    length = 128 * 1024
    payload = {
        f"file-{i:02}": hashlib.shake_256(f"asset {i}".encode()).digest(length)
        for i in range(32)
    }
    for name, data in payload.items():
        (src / name).write_bytes(data)
    git(src, "add", ".")
    git(
        src,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "base",
    )
    dst = [root / f"wt{i}" for i in range(8)]
    for d in dst:
        git(src, "worktree", "add", "--detach", d, "HEAD")
    dirty = bytearray(payload["file-00"])
    dirty[0] ^= 1
    (dst[0] / "file-00").write_bytes(dirty)

    def allocation():
        return union_bytes(
            span for d in [src, *dst] for name in payload for span in extents(d / name)
        )

    before_bytes = allocation()
    assert before_bytes == 9 * len(payload) * length
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.perf_counter_ns()
    result = subprocess.check_output([command, str(width), src, *dst], env=env)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    calls, accepted, different = map(int, result.split())
    assert (calls, accepted, different) == (256 // width, 255 * length, 1)
    after_bytes = allocation()
    assert after_bytes == (len(payload) + 1) * length
    for d in [src, *dst]:
        for name, original in payload.items():
            target = dirty if d == dst[0] and name == "file-00" else original
            assert (d / name).read_bytes() == target
        assert git(d, "status", "--porcelain") == (
            b" M file-00\n" if d == dst[0] else b""
        )
    (dst[1] / "file-01").write_bytes(b"new checkout edit")
    assert all(
        (d / "file-01").read_bytes() == payload["file-01"]
        for d in (src, dst[0], *dst[2:])
    )
    assert git(dst[1], "status", "--porcelain") == b" M file-01\n"
    return dict(
        wall_ms=elapsed,
        cpu_ms=1000
        * ((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)),
        inblock=after.ru_inblock - before.ru_inblock,
        oublock=after.ru_oublock - before.ru_oublock,
        calls=calls,
        accepted=accepted,
        mismatches=different,
        file_data_before=before_bytes,
        file_data_after=after_bytes,
        verified_worktrees=len(dst),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("binary", "scratch", "output"):
        p.add_argument("--" + key, type=Path, required=True)
    a = p.parse_args()
    assert (
        subprocess.check_output(
            ["findmnt", "-n", "-o", "FSTYPE", "-T", a.scratch]
        ).strip()
        == b"btrfs"
    )
    binary = a.binary.resolve(strict=True)
    data = dict(
        status="RUNNING",
        kernel=platform.release(),
        git=subprocess.check_output(["git", "--version"], text=True).strip(),
        binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        trials=[],
    )
    for block, order in enumerate(itertools.permutations((1, 4, 8)), 1):
        for width in order:
            with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
                row = trial(Path(folder).resolve(), binary, width)
            data["trials"].append(dict(block=block, width=width, **row))
            a.output.write_text(json.dumps(data, indent=2) + "\n")
            print(block, width, flush=True)
    data["status"] = "COMPLETE"
    a.output.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
