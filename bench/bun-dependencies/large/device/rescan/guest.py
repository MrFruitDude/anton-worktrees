"""PID 1 for two cold sweeps of the mixed-extent Bun fixture."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import traceback

import device_guest as base

SIZE = base.SIZE
ROOT = base.ROOT


def memo_state(db):
    rows = db.execute("SELECT id,hex(slot),hex(pair),verified_at FROM bun_verified_pairs ORDER BY id").fetchall()
    slots = sorted((slot, pair) for _, slot, pair, _ in rows)
    return {"rows": len(rows), "sha256": hashlib.sha256(json.dumps(rows).encode()).hexdigest(),
            "keys_sha256": hashlib.sha256(json.dumps(slots).encode()).hexdigest()}


def sweep(binary, env):
    passes = []
    start = base.sample()
    for _ in range(8):
        begin = base.sample()
        report = json.loads(base.command(binary, "maintain", env=env | {"STRATA_BUN_OUTPUTS": "1"}))["bun_outputs"]
        base.dio.flush(ROOT, True)
        passes.append({"worker": report, "cost": base.delta(begin, base.sample())})
        assert sum(report[key] for key in (
            "bytes_submitted", "bytes_skipped_mapped_shared", "bytes_skipped_verified_pair",
        )) <= base.BUDGET
        assert report.get("large_max_window_bytes", 0) <= base.WINDOW
        if not report["limited"]:
            break
    else:
        raise AssertionError("sweep failed to complete")
    end = base.sample()
    base.remount()
    allocation = base.capacity()
    settled = base.sample()
    fields = dict.fromkeys(("bytes_submitted", "bytes_accepted", "bytes_skipped_mapped_shared",
                            "bytes_skipped_verified_pair", "ioctl_calls"), 0)
    for row in passes:
        for key in fields:
            fields[key] += row["worker"][key]
    return {"passes": passes, "worker_totals": fields, "through_flush": base.delta(start, end),
            "settle_remount": base.delta(end, settled), "through_remount": base.delta(start, settled),
            "settled_allocation": allocation}


def run():
    assert os.getpid() == 1 and Path("/large-bun-rescan-vm").is_file()
    base.mount(b"proc", "/proc", b"proc")
    base.mount(b"sysfs", "/sys", b"sysfs")
    if not Path(os.fsdecode(base.DISK)).exists():
        base.mount(b"devtmpfs", "/dev", b"devtmpfs")
    args = dict(value.split("=", 1) for value in Path("/proc/cmdline").read_text().split() if "=" in value)
    arm = args["arm"]
    assert args["root"] == "/dev/vda" and arm in ("baseline", "skip")
    binary = f"/usr/bin/worker-{arm}"
    env = {"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "STRATA_HOME": str(ROOT / "state")}
    base.device_mount()
    counter_control = base.calibration()
    empty = base.capacity()
    repo = ROOT / "source"
    worktree = ROOT / "linked"

    def command(*argv):
        return base.command(*argv, env=env)

    command("git", "init", "-qb", "main", repo)
    (repo / ".gitignore").write_text("/node_modules/\n")
    (repo / "tracked").write_text("original\n")
    command("git", "-C", repo, "add", ".")
    command("git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Fixture")
    command("git", "-C", repo, "worktree", "add", "-qb", "linked", worktree)
    (worktree / "tracked").write_text("intentional dirty state\n")
    left, right = repo / base.PACKAGE, worktree / base.PACKAGE
    for path in (left, right):
        path.parent.mkdir(parents=True)
        base.save(path, base.inputs())
        path.chmod(0o755)
        assert path.stat().st_size == SIZE and path.stat().st_nlink == 1
    assert left.stat().st_ino != right.stat().st_ino
    command(binary, "register", repo)
    base.remount()
    before = base.capacity()
    before_maps = base.validate_layout(left, right, shared=False)
    identities = (base.identity(left), base.identity(right))

    first = sweep(binary, env)
    assert first["worker_totals"]["bytes_submitted"] == first["worker_totals"]["bytes_accepted"] == SIZE
    first["fiemap"] = base.validate_layout(left, right, shared=True)
    assert identities == (base.identity(left), base.identity(right))
    db_path, = (ROOT / "state").rglob("*-v4.sqlite3")

    reset_start = base.sample()
    with closing(sqlite3.connect(db_path)) as db, db:
        recorded = memo_state(db)
        assert recorded["rows"] == (8 if arm == "skip" else 0), recorded
        cursor, schedule = db.execute("SELECT state,next_scan FROM bun_cursor WHERE id=1").fetchone()
        assert cursor is None and schedule > 0
        updated = db.execute("UPDATE bun_cursor SET next_scan=0 WHERE id=1 AND state IS NULL AND next_scan>0")
        assert updated.rowcount == 1
    with closing(sqlite3.connect(db_path)) as db, db:
        assert memo_state(db) == recorded
    # Close all SQLite connections and evict fixture file pages. The guest stays
    # on the same kernel boot and the worker starts in a new process as usual.
    base.remount()
    before_second = base.capacity()
    reset_cost = base.delta(reset_start, base.sample())
    second = sweep(binary, env)
    second["fiemap"] = base.validate_layout(left, right, shared=True)
    totals = second["worker_totals"]
    if arm == "skip":
        assert totals["bytes_skipped_mapped_shared"] == 32_568_688, totals
        assert totals["bytes_skipped_verified_pair"] == 33_554_432, totals
        assert totals["bytes_submitted"] == totals["bytes_accepted"] == totals["ioctl_calls"] == 0
    else:
        assert totals["bytes_submitted"] == totals["bytes_accepted"] == SIZE
        assert totals["ioctl_calls"] == 16
        assert totals["bytes_skipped_mapped_shared"] == totals["bytes_skipped_verified_pair"] == 0
    with closing(sqlite3.connect(db_path)) as db, db:
        after = memo_state(db)
        assert after["rows"] == recorded["rows"] and after["keys_sha256"] == recorded["keys_sha256"]
    assert identities == (base.identity(left), base.identity(right))
    checksum = hashlib.sha256()
    for data in base.inputs():
        checksum.update(data)
    assert base.digest(left) == base.digest(right) == checksum.hexdigest()
    assert command("git", "-C", repo, "status", "--porcelain") == ""
    assert command("git", "-C", worktree, "status", "--porcelain") == " M tracked\n"
    base.unmount()
    return {"arm": arm, "position": int(args["position"]), "verified": True, "kernel": os.uname().release,
            "fixture_sha256": checksum.hexdigest(), "file_bytes": SIZE, "counter_control": counter_control,
            "empty_allocation": empty, "before_first_allocation": before, "before_first_fiemap": before_maps,
            "first": first, "next_scan_reset": reset_cost, "memo_state_before_second": recorded,
            "memo_state_after_second": after,
            "before_second_allocation": before_second, "second": second}


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(run()), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        base.LIB.reboot(0x4321fedc)
