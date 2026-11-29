"""Measure and verify opt-in large Bun ranges on a native Btrfs scratch directory."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import signal
import sqlite3
import struct
import subprocess
import tempfile
import time

from bun_maintain import PACKAGE, metadata, write

SIZE = 66_123_120
WINDOW = 4 << 20
BUDGET = 16 << 20
FOLLOWER = 8 << 20
SKIP_COUNTERS = ("bytes_skipped_mapped_shared", "bytes_skipped_verified_pair")


def extents(path):
    capacity = 4096
    data = bytearray(32 + 56 * capacity)
    struct.pack_into("=QQIIII", data, 0, 0, (1 << 64) - 1, 1, 0, capacity, 0)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as handle:
        fcntl.ioctl(handle, 0xC020660B, data, True)
    count = struct.unpack_from("=I", data, 20)[0]
    assert 0 < count < capacity
    extents = [struct.unpack_from("=QQQ16xI", data, 32 + 56 * i) for i in range(count)]
    assert all(physical and not flags & ~0x2001 for _, physical, _, flags in extents), path
    return extents


def sharing(source, dest):
    a, b = extents(source), extents(dest)
    i = j = result = 0
    while i < len(a) and j < len(b):
        ax, ap, an, _ = a[i]
        bx, bp, bn, _ = b[j]
        end = min(ax + an, bx + bn)
        start = max(ax, bx)
        if start < end and ap - ax == bp - bx:
            result += max(0, min(end, source.stat().st_size) - start)
        if end == ax + an:
            i += 1
        if end == bx + bn:
            j += 1
    return result


def sha(path):
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def change(path, where):
    with path.open("r+b", buffering=0) as handle:
        handle.seek(where)
        byte = handle.read(1)
        handle.seek(where)
        handle.write(bytes([byte[0] ^ 1]))
        os.fsync(handle.fileno())


def cpu():
    time_used = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time_used.ru_utime + time_used.ru_stime


def case(root, binary, kind, content, random_content, candidate):
    root.mkdir()
    home, state, source, dest = (root / name for name in ("home", "state", "main", "linked"))
    home.mkdir()
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": os.defpath,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "LANG": "C"}

    def run(*args, enabled=False):
        result = subprocess.run(args, env=env | ({"STRATA_BUN_OUTPUTS": "1"} if enabled else {}),
                                check=True, capture_output=True, text=True, timeout=45)
        return result.stdout

    def git(*args):
        return run("git", "-C", source, "-c", "user.name=Fixture", "-c",
                   "user.email=fixture@example.invalid", *args)

    run("git", "init", "-qb", "main", source)
    (source / ".gitignore").write_text("node_modules/\n")
    (source / "tracked").write_text("original\n")
    git("add", ".")
    git("commit", "-qm", "Fixture")
    git("worktree", "add", "-qb", "linked", dest)
    (dest / "tracked").write_text("intentional dirty worktree\n")
    before_git = run("git", "-C", dest, "status", "--porcelain")
    a, b = source / PACKAGE, dest / PACKAGE
    for directory in (a, b):
        directory.mkdir(parents=True)
    if kind in ("edit-resume", "replace-resume"):
        write(b / "earlier-small-entry", b"an earlier directory entry")
    left, right = a / "payload", b / "payload"
    write(left, content)
    write(right, random_content if kind == "random" else content)
    assert left.stat().st_ino != right.stat().st_ino
    assert left.stat().st_nlink == right.stat().st_nlink == 1
    if kind == "near-eof":
        change(right, SIZE - 1)
    follower = kind in ("edit-resume", "replace-resume")
    if follower:
        write(a / "follower", content[:FOLLOWER])
        write(b / "follower", content[:FOLLOWER])

    watch = [left, right, dest / "tracked"]
    if follower:
        watch += [a / "follower", b / "follower"]
    snapshots = {p: (metadata(p), sha(p)) for p in watch}
    assert sharing(left, right) == 0
    run(binary, "register", source)
    vanilla = json.loads(run(binary, "maintain"))
    assert "bun_outputs" not in vanilla and sharing(left, right) == 0
    database, = state.rglob("*-v4.sqlite3")

    def saved():
        with sqlite3.connect(database) as db:
            value, = db.execute("SELECT state FROM bun_cursor").fetchone()
            assert value is None or len(value) <= 64 << 10
            return json.loads(value) if value else None

    def interrupt_after_ioctl():
        shim = root / "pause-ioctl.so"
        source = Path(__file__).parent / "fixtures" / "bun_pause_ioctl.c"
        run("cc", "-shared", "-fPIC", "-Wall", "-Werror", source, "-o", shim)
        with subprocess.Popen(
            [binary, "maintain"],
            env=env | {"STRATA_BUN_OUTPUTS": "1", "LD_PRELOAD": str(shim)},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as worker:
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    pid, status = os.waitpid(worker.pid, os.WNOHANG | os.WUNTRACED)
                    if pid:
                        assert os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGSTOP
                        break
                    time.sleep(0.01)
                else:
                    raise AssertionError("worker did not pause after FIDEDUPERANGE")
            finally:
                worker.kill()
                worker.wait(timeout=5)

    interrupted_bytes = 0

    def sweep(edit=False):
        nonlocal interrupted_bytes
        passes = []
        for i in range(12):
            wall, children = time.perf_counter_ns(), cpu()
            result = json.loads(run(binary, "maintain", enabled=True))
            timing = {"wall_ms": (time.perf_counter_ns() - wall) / 1e6,
                      "worker_cpu_ms": 1000 * (cpu() - children)}
            report = result["bun_outputs"]
            submitted = report["bytes_submitted"]
            accepted = report["bytes_accepted"]
            assert 0 <= accepted <= submitted
            assert submitted + sum(report[key] for key in SKIP_COUNTERS) <= BUDGET
            assert report.get("large_max_window_bytes", 0) <= WINDOW
            assert report["directory_operations"] <= 512 and report["files_checked"] <= 64
            cursor = saved()
            assert bool(cursor) == report["limited"]
            passes.append(timing | report)
            if i == 0 and edit:
                pending = cursor["pending"]
                assert bytes(pending["path_hash"]) == hashlib.sha256(os.fsencode(PACKAGE / "payload")).digest()
                assert pending["offset"] == BUDGET
                before = right.stat()
                disabled = json.loads(run(binary, "maintain"))
                assert "bun_outputs" not in disabled and saved() == cursor
                if kind == "edit-resume":
                    change(right, BUDGET + 512)
                    after = right.stat()
                    assert after.st_ino == before.st_ino
                else:
                    write(b / "outside-temp", content)
                    (b / "outside-temp").replace(right)
                    assert right.stat().st_ino != before.st_ino
                snapshots[right] = (metadata(right), sha(right))
            if i == 0 and candidate and kind == "interrupted":
                assert cursor["pending"]["offset"] == BUDGET
                interrupt_after_ioctl()
                assert saved() == cursor, "uncommitted progress survived SIGKILL"
                interrupted_bytes = sharing(left, right) - BUDGET
                assert interrupted_bytes == WINDOW
            if i == 1 and candidate and kind == "interrupted":
                assert report["bytes_skipped_mapped_shared"] == WINDOW
                assert report["bytes_skipped_verified_pair"] == 0
                assert accepted == submitted == BUDGET - WINDOW
            if not report["limited"]:
                return passes
        raise AssertionError("Bun scan failed to drain in 12 passes")

    rows = sweep(edit=candidate and follower)
    summed = {key: sum(row.get(key, 0) for row in rows) for key in (
        "bytes_submitted", "bytes_accepted", *SKIP_COUNTERS, "ioctl_calls", "worker_cpu_ms",
        "wall_ms", "large_different_ranges", "large_invalidated_pairs", "large_unavailable_ranges",
    )}
    shared = sharing(left, right)
    shared_follow = sharing(a / "follower", b / "follower") if follower else 0

    if not candidate:
        assert not shared and not shared_follow and summed["bytes_submitted"] == 0
        assert all(summed[key] == 0 for key in SKIP_COUNTERS)
    elif kind == "equal":
        assert shared == SIZE and summed["bytes_accepted"] == SIZE
        assert len(rows) >= 4 and summed["bytes_submitted"] == SIZE
    elif kind == "interrupted":
        assert shared == SIZE and interrupted_bytes == WINDOW
        assert summed["bytes_accepted"] == summed["bytes_submitted"] == SIZE - WINDOW
        assert summed["bytes_skipped_mapped_shared"] == WINDOW
        assert summed["bytes_skipped_verified_pair"] == 0
        assert len(rows) >= 4 and summed["ioctl_calls"] == (SIZE + WINDOW - 1) // WINDOW - 1
    elif kind == "near-eof":
        assert shared == SIZE // WINDOW * WINDOW
        assert summed["bytes_submitted"] == SIZE and summed["large_different_ranges"] == 1
    elif kind == "random":
        assert not shared and summed["bytes_submitted"] == BUDGET
        assert summed["large_different_ranges"] == BUDGET // WINDOW
    else:
        assert shared == (BUDGET if kind == "edit-resume" else 0), (kind, shared, summed, rows)
        assert shared_follow == FOLLOWER and summed["large_invalidated_pairs"] == 1

    assert {p: (metadata(p), sha(p)) for p in watch} == snapshots
    assert run("git", "-C", dest, "status", "--porcelain") == before_git == " M tracked\n"
    return {"passes": rows, "total": summed, "shared_logical_bytes": shared,
            "follower_shared_logical_bytes": shared_follow,
            "interrupted_ioctl_shared_bytes": interrupted_bytes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("btrfs", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    scenarios = ("equal", "near-eof", "random", "edit-resume", "replace-resume", "interrupted")
    parser.add_argument("--case", choices=scenarios, action="append")
    args = parser.parse_args()
    if subprocess.check_output(["stat", "-f", "-c", "%T", args.btrfs]).strip() != b"btrfs":
        parser.error("scratch must be native Btrfs")
    rng = random.Random(20261129)
    payload, unrelated = rng.randbytes(SIZE), rng.randbytes(SIZE)
    report = {"kernel": os.uname().release, "logical_bytes": SIZE,
              "max_pass_bytes": BUDGET, "max_window_bytes": WINDOW, "cases": {}}
    for idx, scenario in enumerate(args.case or scenarios):
        kinds = ("baseline", "candidate") if idx % 2 == 0 else ("candidate", "baseline")
        report["cases"][scenario] = {}
        for arm in kinds:
            with tempfile.TemporaryDirectory(prefix="strata-large-bun-", dir=args.btrfs) as temp:
                report["cases"][scenario][arm] = case(
                    Path(temp) / "case", getattr(args, arm).resolve(), scenario,
                    payload, unrelated, candidate=arm == "candidate",
                )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
