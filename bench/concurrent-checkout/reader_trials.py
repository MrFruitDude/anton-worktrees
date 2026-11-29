"""Measure concurrent native worktree creation under the seed cache lock."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import tempfile
from threading import Barrier
import time

from worktree_io import extents, union_bytes


def cmd(args, env, check=True):
    return subprocess.run(args, env=env, capture_output=True, check=check, timeout=120)


def parallel(commands, env):
    gate = Barrier(len(commands) + 1)

    def run(args):
        gate.wait(timeout=20)
        return cmd(args, env, False)

    def cpu():
        child = resource.getrusage(resource.RUSAGE_CHILDREN)
        return child.ru_utime + child.ru_stime

    with ThreadPoolExecutor(len(commands)) as pool:
        jobs = [pool.submit(run, c) for c in commands]
        first = cpu()
        start = time.monotonic_ns()
        gate.wait()
        output = [j.result() for j in jobs]
        return output, dict(
            wall_ms=(time.monotonic_ns() - start) / 1e6,
            child_cpu_ms=(cpu() - first) * 1e3,
        )


def data_bytes(roots, names):
    paths = [root / name for root in roots for name in names]
    if platform.system() == "Darwin":
        from t3_builtin_cache import apfs_stream

        groups = {}
        for p in paths:
            stream, allocated, _, _ = apfs_stream(p)
            assert groups.setdefault(stream, allocated) == allocated
        return sum(groups.values())
    return union_bytes(span for p in paths for span in extents(p))


def study(a, base):
    repo = base / "repo"
    parent = base / "trees"
    parent.mkdir()
    h = base / "home"
    h.mkdir()
    env = dict(
        PATH=str(a.git.parent) + ":/usr/bin:/bin:/usr/sbin:/sbin",
        HOME=str(h),
        LC_ALL="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        STRATA_HOME=str(base / "state"),
        STRATA_TRACE=str(base / "trace"),
    )
    git = lambda *args: cmd([a.git, "-C", repo, *args], env).stdout
    cmd([a.git, "init", "-q", "-b", "main", repo], env)
    truth = {}
    for i in range(a.files):
        n = f"file-{i:03}"
        data = hashlib.shake_256(n.encode()).digest(a.file_bytes)
        (repo / n).write_bytes(data)
        truth[n] = hashlib.sha256(data).digest()
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    cmd([a.old, "register", repo], env)
    out = cmd([a.old, "warm"], env)
    assert any(json.loads(line).get("warm") for line in out.stdout.splitlines())
    manifests = list((base / "state").rglob("index.sha256"))
    assert len(manifests) == 1
    tree = manifests[0].parent / "tree"
    lock = tree.parent.parent / "lock"

    def call(arm, dest):
        start = (
            [a.git]
            if arm == "stock"
            else [a.old if arm == "exclusive" else a.new, "dispatch", a.git]
        )
        return [*start, "-C", repo, "worktree", "add", "--detach", dest, "HEAD"]

    def hits():
        fp = base / "trace"
        return fp.read_text().splitlines().count("seed-hit") if fp.exists() else 0

    def verify(dests):
        listing = git("worktree", "list", "--porcelain", "-z").split(b"\0")
        assert {
            Path(os.fsdecode(l[9:])) for l in listing if l.startswith(b"worktree ")
        } == {repo, *dests}, listing
        for path in dests:
            assert not git("-C", path, "status", "--porcelain")
            assert git("-C", path, "rev-parse", "HEAD") == git("rev-parse", "HEAD")
            assert all(
                hashlib.sha256((path / n).read_bytes()).digest() == d
                for n, d in truth.items()
            )
        first = next(iter(truth))
        (dests[0] / first).write_bytes(b"independent change")
        assert git("-C", dests[0], "status", "--porcelain") == f" M {first}\n".encode()
        for guard in [repo, tree, *dests[1:]]:
            assert hashlib.sha256((guard / first).read_bytes()).digest() == truth[first]
        for path in dests:
            git("worktree", "remove", "--force", path)

    rows = []
    for block, order in enumerate(
        itertools.permutations(("stock", "exclusive", "shared")), 1
    ):
        for arm in order:
            dests = [parent / f"tree-{i}" for i in range(4)]
            before = hits()
            output, timing = parallel([call(arm, d) for d in dests], env)
            assert all(x.returncode == 0 for x in output), [
                (x.returncode, x.stderr) for x in output
            ]
            hcount = hits() - before
            statuses, refresh = parallel(
                [[a.git, "-C", d, "status", "--porcelain"] for d in dests], env
            )
            assert all(r.returncode == 0 and not r.stdout for r in statuses)

            # Incremental unique payload, with the source and prepared seed charged as baseline.
            baseline = [repo] if arm == "stock" else [repo, tree]
            capacity = data_bytes([*baseline, *dests], truth) - data_bytes(
                baseline, truth
            )
            verify(dests)
            rows.append(
                dict(
                    block=block,
                    arm=arm,
                    seed_hits=hcount,
                    worktrees=4,
                    additional_payload=capacity,
                    first_status=refresh,
                    **timing,
                )
            )
        print("block", block, flush=True)
    controls = []
    for arm in ("exclusive", "shared"):
        for mode in ("reader", "writer"):
            with lock.open("rb") as file:
                fcntl.flock(file, fcntl.LOCK_SH if mode == "reader" else fcntl.LOCK_EX)
                dest = parent / "control"
                first = hits()
                cmd(call(arm, dest), env)
                assert hits() - first == int(arm == "shared" and mode == "reader")
                clear = cmd([a.new, "clear-seeds"], env, False)
                assert (
                    clear.returncode and b"cache busy" in clear.stderr and tree.is_dir()
                )
                verify([dest])
                controls.append(
                    dict(
                        arm=arm,
                        held=mode,
                        hits=hits() - first,
                        clear_exit=clear.returncode,
                    )
                )
        dest = parent / "same"
        out, _ = parallel([call(arm, dest), call(arm, dest)], env)
        assert sum(x.returncode == 0 for x in out) == 1
        verify([dest])
        controls.append(
            dict(arm=arm, same_destination_exits=sorted(x.returncode for x in out))
        )
    cmd([a.new, "clear-seeds"], env)
    assert not tree.exists()
    return dict(
        status="COMPLETE",
        system=platform.system(),
        arch=platform.machine(),
        git=git("--version").decode().strip(),
        bytes_per_tree=len(truth) * a.file_bytes,
        files_per_tree=len(truth),
        binaries={
            k: hashlib.sha256(getattr(a, k).read_bytes()).hexdigest()
            for k in ("git", "old", "new")
        },
        trials=rows,
        controls=controls,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("git", "old", "new", "scratch", "output"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--files", type=int, default=128)
    p.add_argument("--file-bytes", type=int, default=65536)
    args = p.parse_args()
    assert (
        hashlib.sha256(args.old.read_bytes()).digest()
        != hashlib.sha256(args.new.read_bytes()).digest()
    )
    with tempfile.TemporaryDirectory(dir=args.scratch) as folder:
        base = Path(folder).resolve()
        try:
            result = study(args, base)
        finally:
            if (base / "state").is_dir():
                cmd(
                    [args.new, "clear-seeds"],
                    dict(
                        os.environ,
                        HOME=str(base / "home"),
                        STRATA_HOME=str(base / "state"),
                    ),
                )

    args.output.write_text(json.dumps(result, indent=2) + "\n")
