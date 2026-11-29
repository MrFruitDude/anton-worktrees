"""Measure first and second stock Git status after checksummed Btrfs worktree creation."""

import argparse
import hashlib
import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def call(args, env):
    return subprocess.check_output(args, env=env, stderr=subprocess.PIPE)


def trace(git, dst, env, where, preload):
    path = where / "trace.jsonl"
    path.unlink(missing_ok=True)
    e = dict(env, GIT_TRACE2_EVENT=str(path))
    options = [] if preload == "default" else ["-c", "core.preloadIndex=false"]
    begin = time.monotonic_ns()
    status = call([git, "-C", dst, *options, "status", "--porcelain"], e)
    wall = (time.monotonic_ns() - begin) / 1e6
    assert not status
    events = [json.loads(line) for line in path.read_text().splitlines()]
    counters = {
        x["key"]: int(x["value"])
        for x in events
        if x.get("category") == "index"
        and x.get("key")
        in ("refresh/sum_scan", "refresh/sum_lstat", "preload/sum_lstat")
    }
    assert "refresh/sum_scan" in counters and "refresh/sum_lstat" in counters
    return dict(wall_ms=wall, counters=counters)


def run(base, git, anton, count, size):
    repo, dst = base / "repo", base / "checkout"
    env = dict(
        PATH=os.environ["PATH"],
        HOME=str(base / "home"),
        LANG="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        STRATA_HOME=str(base / "state"),
        STRATA_TRACE=str(base / "hits"),
    )
    (base / "home").mkdir()
    call([git, "init", "-q", "-b", "main", repo], env)
    expected = {}
    for i in range(count):
        name = f"d{i % 16}/f{i}.bin"
        data = hashlib.shake_256(name.encode()).digest(size)
        path = repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        expected[name] = hashlib.sha256(data).digest()
    call([git, "-C", repo, "add", "."], env)
    call(
        [
            git,
            "-C",
            repo,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "base",
        ],
        env,
    )
    call([anton, "register", repo], env)
    assert b"true" in call([anton, "warm"], env)
    runs = []
    arms = list(itertools.product(("git", "alpha4"), ("default", "disabled")))
    for n, positions in enumerate(
        ((0, 1, 2, 3), (1, 3, 0, 2), (3, 2, 1, 0), (2, 0, 3, 1)), 1
    ):
        for idx in positions:
            arm, preload = arms[idx]
            prefix = [git] if arm == "git" else [anton, "dispatch", git]
            hits = base / "hits"
            before = hits.read_bytes() if hits.exists() else b""
            call([*prefix, "-C", repo, "worktree", "add", "--detach", dst, "HEAD"], env)
            assert (hits.read_bytes() if hits.exists() else b"") == before + (
                b"seed-hit\n" if arm == "alpha4" else b""
            )
            first = trace(git, dst, env, base, preload)
            second = trace(git, dst, env, base, preload)
            assert all(
                hashlib.sha256((dst / name).read_bytes()).digest() == digest
                for name, digest in expected.items()
            )
            call([git, "-C", repo, "worktree", "remove", "--force", dst], env)
            runs.append(
                dict(block=n, arm=arm, preload=preload, first=first, second=second)
            )
    call([anton, "clear-seeds"], env)
    return dict(files=count, file_bytes=size, runs=runs)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("git", "anton", "scratch", "output"):
        p.add_argument("--" + n, required=True, type=Path)
    a = p.parse_args()
    assert (
        subprocess.check_output(
            ["findmnt", "-n", "-o", "FSTYPE", "-T", a.scratch]
        ).strip()
        == b"btrfs"
    )
    d = dict(
        status="RUNNING",
        git=subprocess.check_output([a.git, "--version"], text=True).strip(),
        binary_sha256=hashlib.sha256(a.anton.read_bytes()).hexdigest(),
        cases=[],
    )
    for count, size in ((128, 131072), (2048, 8192)):
        with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
            d["cases"].append(
                run(
                    Path(folder).resolve(),
                    a.git.resolve(),
                    a.anton.resolve(),
                    count,
                    size,
                )
            )
        a.output.write_text(json.dumps(d, indent=2) + "\n")
    d["status"] = "COMPLETE"
    a.output.write_text(json.dumps(d, indent=2) + "\n")
