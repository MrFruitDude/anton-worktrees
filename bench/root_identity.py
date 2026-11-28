"""Compare the installed Linux worker's root-identity checks on private Btrfs fixtures."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import subprocess
import tempfile
import time


def benchmark(baseline, candidate, scratch, pairs, count):
    shas = {label: hashlib.sha256(binary.read_bytes()).hexdigest()
            for label, binary in (("baseline", baseline), ("candidate", candidate))}
    if shas["baseline"] == shas["candidate"] or not 1 <= count <= 2048 or pairs < 2:
        raise ValueError("Compare distinct executables, 1 to 2048 files and at least two pairs")
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", scratch], text=True).strip()
    if fs != "btrfs":
        raise ValueError(f"Scratch must use Btrfs, found {fs}")
    samples = []
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        base = Path(tmp)
        repo, linked = base / "repo", base / "linked"
        env = {**os.environ, "HOME": tmp, "PATH": os.defpath, "LC_ALL": "C",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
               "XDG_CONFIG_HOME": str(base / "config"), "STRATA_REAL_GIT": shutil.which("git", path=os.defpath)}
        def run(*args):
            return subprocess.check_output(args, env=env, text=True)
        run("git", "init", "-q", repo)
        rng = random.Random(114)
        checksums = {}
        for i in range(count):
            name = Path(f"dir-{i % 16:02d}") / f"asset-{i:04d}"
            data = rng.randbytes(8192)
            (repo / name).parent.mkdir(exist_ok=True)
            (repo / name).write_bytes(data)
            checksums[name] = hashlib.sha256(data).digest()
        run("git", "-C", repo, "add", ".")
        run("git", "-C", repo, "-c", "user.name=Fixture", "-c",
            "user.email=fixture@example.invalid", "commit", "-qm", "sample")
        for layout in ("shared", "independent"):
            for pair in range(pairs):
                order = [("baseline", baseline), ("candidate", candidate)]
                if pair % 2:
                    order.reverse()
                for label, binary in order:
                    run("git", "-C", repo, "worktree", "add", "-q", "--detach", linked)
                    if layout == "shared":
                        for name in checksums:
                            with (repo / name).open("rb") as src, (linked / name).open("wb") as dst:
                                fcntl.ioctl(dst, 0x40049409, src.fileno())  # FICLONE
                    env["STRATA_HOME"] = str(base / f"{layout}-{pair}-{label}")
                    run(binary, "register", repo)
                    before = resource.getrusage(resource.RUSAGE_CHILDREN)
                    start = time.monotonic_ns()
                    reports = [json.loads(line) for line in run(binary, "maintain").splitlines()]
                    elapsed = time.monotonic_ns() - start
                    after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    record = next(r for r in reports if "files_checked" in r)
                    counter = "bytes_accepted" if layout == "independent" else "bytes_skipped_mapped_shared"
                    assert record["status"] == "complete" and record["files_checked"] == count, record
                    assert record[counter] == count * 8192, record
                    assert all(hashlib.sha256((linked / p).read_bytes()).digest() == digest
                               for p, digest in checksums.items())
                    assert not run("git", "-C", linked, "status", "--porcelain")
                    samples.append(dict(layout=layout, pair=pair + 1, arm=label, wall_ms=elapsed / 1e6,
                        user_ms=(after.ru_utime-before.ru_utime)*1000,
                        system_ms=(after.ru_stime-before.ru_stime)*1000, report=record))
                    run("git", "-C", repo, "worktree", "remove", linked)
    return dict(binary_sha256=shas, filesystem=fs, kernel=os.uname().release,
                files=count, pairs=pairs, trials=samples)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--files", type=int, default=1024)
    args = parser.parse_args()
    with args.output.open("x") as stream:
        json.dump(benchmark(args.baseline.resolve(), args.candidate.resolve(), args.scratch.resolve(),
                            args.pairs, args.files), stream, indent=2)
        stream.write("\n")
