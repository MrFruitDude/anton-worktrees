"""Dedicated PID 1 guest for the discovery I/O trial."""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time

from device_io import delta, flush, linux_stats

VOLUME = Path("/fixture")
WATCH = VOLUME / "trees"
STATE = VOLUME / "state"
CURSOR = STATE / "discovery.json"
DEVICE = Path("/sys/block/vdb/stat")
ENV = dict(HOME="/tmp", STRATA_HOME=str(STATE), PATH="/usr/bin:/bin",
           LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
COUNTS = (16, 16)
LIBC = ctypes.CDLL(None, use_errno=True)


def checked(call, *args):
    if call(*args):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), args)


def mount(source, target, filesystem, flags=0):
    checked(LIBC.mount, os.fsencode(source), os.fsencode(target),
            os.fsencode(filesystem), ctypes.c_ulong(flags), None)


def cli(arm, *args):
    result = subprocess.run([f"/usr/bin/{arm}", *args], env=ENV, check=True,
                            capture_output=True, timeout=30)
    return result.stdout, result.stderr


def sample():
    fields = DEVICE.read_text().split()
    return dict(raw=[int(value) for value in fields],
                **linux_stats(" ".join(fields)))


def fixture_inventory():
    names = sorted(str(path.relative_to(WATCH)) for path in WATCH.rglob("*"))
    expected = sorted([
        *(str(i) for i in range(COUNTS[0])),
        *(f"{i}/{n}" for i in range(COUNTS[0]) for n in range(COUNTS[1])),
    ])
    assert names == expected
    allocated = sum((WATCH / name).stat().st_blocks * 512 for name in names)
    assert all((WATCH / name).is_dir() for name in names)
    return dict(directories=len(names) + 1, terminal_directories=COUNTS[0] * COUNTS[1],
                descendant_directory_stat_blocks_bytes=allocated,
                names_sha256=hashlib.sha256("\n".join(names).encode()).hexdigest())


def state_inventory():
    return {
        str(path.relative_to(STATE)): dict(
            bytes=info.st_size,
            allocated_bytes=info.st_blocks * 512,
            inode=info.st_ino,
        )
        for path in sorted(STATE.rglob("*"))
        if stat.S_ISREG((info := path.stat()).st_mode)
    }


def control():
    probe = VOLUME / "counter-control"
    payload = hashlib.shake_128(b"discovery device control").digest(1024 * 1024)
    before = sample()
    with probe.open("wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    flush(VOLUME, True)
    written = sample()
    assert probe.read_bytes() == payload
    read = sample()
    writes, reads = delta(before, written), delta(written, read)
    assert writes["write_bytes"] >= len(payload) and writes["write_ops"]
    assert reads["read_bytes"] >= len(payload) and reads["read_ops"]
    return dict(start=before, written=written, read=read, writes=writes, reads=reads)


def setup():
    WATCH.mkdir()
    for i in range(COUNTS[0]):
        bucket = WATCH / str(i)
        bucket.mkdir()
        for n in range(COUNTS[1]):
            (bucket / str(n)).mkdir()
    assert cli("baseline", "watch", str(WATCH)) == (b"", b"")
    assert not CURSOR.exists()
    assert json.loads((STATE / "trusted-roots.json").read_text()) == [str(WATCH)]
    flush(VOLUME, True)
    return dict(fixture=fixture_inventory(), initial_state=state_inventory())


def measure(arm, cache, flush_mode):
    assert not CURSOR.exists()
    if cache == "primed":
        for directory, _, _ in os.walk(WATCH):
            marker = Path(directory) / ".git"
            assert not marker.exists()
        for path in STATE.iterdir():
            if path.is_file():
                path.read_bytes()
    start = sample()
    passes = []
    for _ in range(80):
        assert cli(arm, "maintain") == (b"", b"")
        after_command = sample()
        if flush_mode == "each":
            flush(VOLUME, True)
        after_tick = sample()
        cursor = json.loads(CURSOR.read_text())
        assert cursor["depth"] == 2
        assert list(cursor["scans"]) == [str(WATCH)]
        progress = cursor["scans"][str(WATCH)]
        info = CURSOR.stat()
        passes.append(dict(after_command=after_command, after_tick=after_tick,
                           after_cursor_read=sample(),
                           progress=progress, cursor_bytes=info.st_size,
                           cursor_allocated_bytes=info.st_blocks * 512, cursor_inode=info.st_ino))
        if "rescan_at" in progress:
            assert list(progress) == ["rescan_at"]
            assert progress["rescan_at"] > time.time()
            break
        assert progress["stack"]
    else:
        raise RuntimeError("maintain did not finish the discovery sweep")
    assert len({row["cursor_inode"] for row in passes}) == len(passes)
    flush(VOLUME, True)
    end = sample()
    assert all(row["after_tick"]["raw"][:3] == row["after_cursor_read"]["raw"][:3]
               for row in passes)
    status = json.loads(cli(arm, "status")[0])
    assert status["registered"] == {} and status["excluded"] == []
    assert status["trusted_roots"] == [str(WATCH)]
    return dict(start=start, end=end, total=delta(start, end), passes=passes,
                kernel=os.uname().release, fixture=fixture_inventory(),
                final_state=state_inventory(), control=control())


def git(*args):
    return subprocess.run(["/usr/bin/git", *args], env=ENV, check=True,
                          capture_output=True, timeout=30).stdout


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def durable_state():
    return dict(registry=digest(STATE / "repositories.json"),
                watch=digest(STATE / "trusted-roots.json"))


def crash_setup():
    for name in ("durable", "new-main"):
        repo = WATCH / name
        git("init", "--initial-branch=main", str(repo))
        git("-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "--allow-empty", "-m", "Synthetic root")
    assert cli("candidate", "register", str(WATCH / "durable")) == (b"", b"")
    git("-C", str(WATCH / "new-main"), "worktree", "add", "--detach", str(WATCH / "15/15"))
    flush(VOLUME, True)
    row = durable_state()
    assert row["registry"] and row["watch"] and not CURSOR.exists()
    return row


def get_progress():
    return json.loads(CURSOR.read_text())["scans"][str(WATCH)]


def maintenance_with_enrollment():
    stdout, stderr = cli("candidate", "maintain")
    assert not stderr, stderr
    reports = [json.loads(line) for line in stdout.splitlines()]
    assert reports and all(report["status"] == "idle" for report in reports), reports


def crash(scenario):
    if scenario == "stale":
        maintenance_with_enrollment()
        assert get_progress()["stack"]
        flush(VOLUME, True)
    durable_cursor = digest(CURSOR)
    registry_before = durable_state()
    start = sample()
    maintenance_with_enrollment()
    assert get_progress()["stack"]
    observed_cursor = digest(CURSOR)
    assert durable_state() == registry_before
    end = sample()
    assert observed_cursor != durable_cursor
    assert end["write_bytes"] == start["write_bytes"], delta(start, end)
    print("CRASH_READY " + json.dumps(dict(durable_cursor=durable_cursor,
                                           unflushed_cursor=observed_cursor,
                                           before_unflushed_tick=start,
                                           after_unflushed_tick=end)), flush=True)
    while True:
        time.sleep(60)


def recover():
    cursor_on_reboot = digest(CURSOR)
    state_on_reboot = durable_state()
    status_before = json.loads(cli("candidate", "status")[0])
    durable = {str(WATCH / "durable/.git"): str(WATCH / "durable")}
    discovered = {str(WATCH / "new-main/.git"): str(WATCH / "new-main")}
    assert status_before["registered"] == durable
    assert status_before["trusted_roots"] == [str(WATCH)]
    for passes in range(1, 80):
        maintenance_with_enrollment()
        progress = get_progress()
        if "rescan_at" in progress:
            assert list(progress) == ["rescan_at"]
            break
    else:
        raise RuntimeError("recovery sweep did not finish")
    status_after = json.loads(cli("candidate", "status")[0])
    assert status_after["registered"] == durable | discovered, status_after
    assert status_after["trusted_roots"] == status_before["trusted_roots"]
    assert durable_state()["watch"] == state_on_reboot["watch"]
    flush(VOLUME, True)
    return dict(cursor_on_reboot=cursor_on_reboot, state_on_reboot=state_on_reboot,
                status_on_reboot=status_before, status_after_sweep=status_after,
                final_progress=progress, passes=passes)


def main():
    assert os.getpid() == 1 and Path("/discovery-io-vm").is_file()
    mount("proc", "/proc", "proc")
    mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        mount("devtmpfs", "/dev", "devtmpfs")
    config = dict(arg.split("=", 1) for arg in Path("/proc/cmdline").read_text().split()
                  if "=" in arg)
    assert config["root"] == "/dev/vda" and config["init"] == "/init"
    mount("/dev/vdb", VOLUME, "btrfs", 1024)  # MS_NOATIME
    if config["mode"] == "setup":
        row = setup()
    elif config["mode"] == "measure":
        row = measure(config["arm"], config["cache"], config["flush"])
    elif config["mode"] == "crash_setup":
        row = crash_setup()
    elif config["mode"] == "crash":
        crash(config["scenario"])
    elif config["mode"] == "recover":
        row = recover()
    else:
        raise RuntimeError(config)
    checked(LIBC.umount, os.fsencode(VOLUME))
    print("DISCOVERY_RESULT " + json.dumps(row), flush=True)
    LIBC.reboot(0x4321fedc)


if __name__ == "__main__":
    main()
