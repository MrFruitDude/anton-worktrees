"""Run one backlog comparison arm as PID 1 in a disposable Btrfs guest."""
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import time
import traceback

import device_io as dio
import queue_guest as guest
from worktree_io import extents, union_bytes

MOUNT = Path("/fixture")
BINARY = "/usr/bin/strata-worktrees"


def measure():
    assert os.getpid() == 1 and Path("/backlog-device-vm").exists()
    guest.mount("proc", "/proc", "proc")
    guest.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        guest.mount("devtmpfs", "/dev", "devtmpfs")
    args = dict(arg.split("=", 1) for arg in Path("/proc/cmdline").read_text().split() if "=" in arg)
    assert args["root"] == "/dev/vda" and args["schedule"] in ("single", "backlog")
    guest.mount("/dev/vdb", MOUNT, "btrfs", 1024)
    control = guest.counter_control()
    root = MOUNT / "data"
    root.mkdir()
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), STRATA_HOME=str(root / "private"),
               LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_OPTIONAL_LOCKS="0")

    def run(*cmd):
        return subprocess.run(cmd, env=env, cwd=root, check=True, capture_output=True,
                              timeout=120).stdout

    def git(tree, *cmd):
        return run("git", "-C", tree, "-c", "user.name=Fixture",
                   "-c", "user.email=fixture@example.invalid", *cmd)

    run("chattr", "+m", root)
    source = root / "source"
    run("git", "init", "-q", "-b", "main", source)
    generator = random.Random(54)
    names = [f"file-{i:04d}" for i in range(640)]
    for name in names:
        (source / name).write_bytes(generator.randbytes(8192))
    git(source, "add", ".")
    git(source, "commit", "-qm", "fixture")
    trees = [source, *(root / f"linked-{i}" for i in range(8))]
    for tree in trees[1:]:
        git(source, "worktree", "add", "-q", "--detach", tree, "HEAD")
    dirty = trees[-1] / names[0]
    stable_dirty = dirty.read_bytes()
    old = dirty.stat()
    dirty.write_bytes(b"private!" + stable_dirty[8:])
    os.utime(dirty, ns=(old.st_atime_ns, old.st_mtime_ns))
    paths = [tree / name for tree in trees for name in names]

    def inspect():
        digest = hashlib.sha256()
        for path in paths:
            digest.update(path.read_bytes())
        return dict(sha256=digest.hexdigest(),
                    statuses=[git(tree, "status", "--porcelain=v1").decode() for tree in trees],
                    tracked_bytes=union_bytes(span for path in paths for span in extents(path)))

    dio.flush(MOUNT, True)
    before = inspect()
    assert before["statuses"] == [""] * 8 + [" M file-0000\n"]
    run(BINARY, "register", source)
    dio.flush(MOUNT, True)
    Path("/proc/sys/vm/drop_caches").write_text("3\n")
    baseline = guest.sample()
    start = time.monotonic()
    backlog = args["schedule"] == "backlog"

    def tick():
        io_start = guest.sample()
        begin = time.monotonic()
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        cmd = [BINARY, "maintain", *(["--backlog"] if backlog else [])]
        reports = [json.loads(line) for line in run("nice", "-n", "15", "ionice", "-c", "3",
                                                  *cmd).splitlines()]
        elapsed = time.monotonic() - begin
        used = resource.getrusage(resource.RUSAGE_CHILDREN)
        assert 1 <= len(reports) <= (8 if backlog else 1)
        assert elapsed <= 60
        assert all(r["status"] == "limited" for r in reports[:-1])
        assert all(r["files_checked"] <= 2048 and r["reindexed_worktrees"] <= 2 and
                   r["bytes_submitted"] + r["bytes_skipped_mapped_shared"] <= 128 << 20
                   for r in reports)
        return dict(reports=reports, wall_s=elapsed,
                    cpu_s=(used.ru_utime-usage.ru_utime) + (used.ru_stime-usage.ru_stime),
                    io_sample=dio.delta(io_start, guest.sample()))

    ticks = []
    for _ in range(32):
        item = tick()
        ticks.append(item)
        if item["reports"][-1]["status"] in ("complete", "idle"):
            break
        assert item["reports"][-1]["status"] == "limited"
        time.sleep(0.25)
    else:
        raise RuntimeError("backlog did not drain")
    elapsed = time.monotonic() - start
    before_flush = guest.sample()
    dio.flush(MOUNT, True)
    drained = guest.sample()

    idle = [tick() for _ in range(5)]
    assert all(len(item["reports"]) == 1 and item["reports"][0]["status"] == "idle" for item in idle)
    dio.flush(MOUNT, True)
    idle_end = guest.sample()
    after = inspect()
    assert after["sha256"] == before["sha256"] and after["statuses"] == before["statuses"]
    assert after["tracked_bytes"] < before["tracked_bytes"] / 8

    path = trees[1] / names[1]
    original = path.read_bytes()
    old = path.stat()
    edit = bytes([original[0] ^ 1]) + original[1:]
    with path.open("r+b") as stream:
        stream.write(edit)
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert path.stat().st_size == old.st_size and path.stat().st_mtime_ns == old.st_mtime_ns
    assert path.read_bytes() == edit and git(trees[1], "status", "--porcelain=v1") == b" M file-0001\n"
    assert all((tree / names[1]).read_bytes() == original for tree in trees if tree != trees[1])
    assert (source / names[0]).read_bytes() == stable_dirty
    assert dirty.read_bytes() == b"private!" + stable_dirty[8:]
    return dict(pair=int(args["pair"]), mode=args["schedule"], kernel=os.uname().release,
                counter_control=control, ticks=ticks, idle=idle, elapsed_s=elapsed,
                before=before, after=after, verified_isolated_edit=True,
                counters=dict(baseline=baseline, before_flush=before_flush, drained=drained,
                              after_idle=idle_end),
                io_drain=dio.delta(baseline, drained), io_final_flush=dio.delta(before_flush, drained),
                io_idle=dio.delta(drained, idle_end))


if __name__ == "__main__":
    try:
        print("RESULT", json.dumps(measure(), separators=(",", ":")), flush=True)
        os.sync()
        guest.LIB.reboot(0x4321FEDC)
    except BaseException:
        traceback.print_exc()
        os.sync()
        guest.LIB.reboot(0x01234567)
        raise
