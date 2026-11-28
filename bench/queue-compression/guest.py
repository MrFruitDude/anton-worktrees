"""PID 1 of a disposable KVM guest. The database alone lives on dedicated vdb."""
from contextlib import closing
import ctypes
import array
import fcntl
import json
import os
from pathlib import Path
import resource
import signal
import time
import traceback

import device_io as dio
import workload as w

LIB = ctypes.CDLL(None, use_errno=True)
MOUNT = Path("/fixture")
DB = MOUNT / "private" / "queue.sqlite3"
SRC = Path("/input.sqlite3")


def mount(source, target, fs, flags=0, options=None):
    if LIB.mount(os.fsencode(source), os.fsencode(target), fs.encode(), ctypes.c_ulong(flags), options):
        raise OSError(ctypes.get_errno(), f"mounting {source} on {target}")


def cpu():
    t = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
    busy = sum(t[i] for i in (0, 1, 2, 5, 6)) / os.sysconf("SC_CLK_TCK")
    proc = sum(u.ru_utime + u.ru_stime for u in (resource.getrusage(resource.RUSAGE_SELF),
                                                   resource.getrusage(resource.RUSAGE_CHILDREN)))
    return busy, proc


def sample():
    return dio.linux_stats(Path("/sys/block/vdb/stat").read_text())


def usage():
    fs, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    return {k: int((fs / "allocation" / k / "disk_used").read_text())
            for k in ("data", "metadata", "system")}


def crash():
    pid = os.fork()
    if not pid:
        try:
            db = w.connect(DB)
            db.execute("PRAGMA cache_size=32")
            db.execute("PRAGMA cache_spill=ON")
            db.execute("BEGIN IMMEDIATE")
            db.executemany("UPDATE files SET offset=90112,pending=1 WHERE id=?", [(i,) for i in w.IDS])
            os.kill(os.getpid(), signal.SIGSTOP)
        finally:
            os._exit(90)
    _, status = os.waitpid(pid, os.WUNTRACED)
    if not os.WIFSTOPPED(status):
        raise ValueError("writer exited without pause")
    try:
        dio.flush(MOUNT, True)
        journal = Path(str(DB) + "-journal")
        with journal.open("rb") as stream:
            header = stream.read(8)
        assert header == bytes.fromhex("d9d505f920a163d7")
        size = journal.stat().st_size
    finally:
        os.kill(pid, signal.SIGKILL)
        assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == -signal.SIGKILL
    return size


def resume():
    with closing(w.connect(DB)) as c:
        assert c.execute("SELECT sum(pending),sum(offset) FROM files").fetchone() == (0, 0)
    assert not Path(str(DB) + "-journal").exists()


def counter_control():
    file = MOUNT / "probe"
    data = os.urandom(1 << 20)
    start = sample()
    with file.open("wb") as s:
        s.write(data)
        s.flush()
        os.fsync(s.fileno())
        os.posix_fadvise(s.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    dio.flush(MOUNT, True)
    middle = sample()
    assert file.read_bytes() == data
    end = sample()
    file.unlink()
    dio.flush(MOUNT, True)
    ctrl = {"write": dio.delta(start, middle), "read": dio.delta(middle, end)}
    assert ctrl["read"]["read_bytes"] >= len(data) and ctrl["write"]["write_bytes"] >= len(data)
    assert ctrl["read"]["read_ops"] and ctrl["write"]["write_ops"]
    return ctrl


def inode_flags(path, add=0):
    fd=os.open(path,os.O_RDONLY | os.O_NOFOLLOW)
    try:
        flags=array.array("L",[0])
        fcntl.ioctl(fd,0x80086601,flags,True)  # FS_IOC_GETFLAGS, Linux x86-64
        if add:
            flags[0] |= add
            fcntl.ioctl(fd,0x40086602,flags)
            fcntl.ioctl(fd,0x80086601,flags,True)
        return flags[0]
    finally:
        os.close(fd)


def guest():
    assert os.getpid() == 1 and SRC.is_file() and Path("/queue-vm").exists()
    mount("proc", "/proc", "proc")
    mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        mount("devtmpfs", "/dev", "devtmpfs")
    args = dict(s.split("=", 1) for s in Path("/proc/cmdline").read_text().split() if "=" in s)
    assert args["root"] == "/dev/vda"
    explicit = args["property"] == "zstd"
    volume = args["volume"]
    assert volume in {"plain", "zstd", "zstd_parent_m"}
    options = b"compress=zstd:3" if volume.startswith("zstd") else None
    def open_mount():
        mount("/dev/vdb", MOUNT, "btrfs", 1024, options)
    def remount():
        if LIB.umount(os.fsencode(MOUNT)):
            raise OSError(ctypes.get_errno(), "unmount")
        open_mount()
    open_mount()
    DB.parent.mkdir(mode=0o700)
    if volume=="zstd_parent_m":
        assert inode_flags(DB.parent, 0x400) & 0x400  # FS_NOCOMP_FL
    control = counter_control()
    remount()
    row = dict(pair=int(args["pair"]), property=args["property"], volume=volume, phases={},
               allocation={"empty": usage()}, control=control, hashes={},
               sqlite_version=w.sqlite3.sqlite_version, mountinfo=next(s for s in
               Path("/proc/self/mountinfo").read_text().splitlines() if " /fixture " in s))
    def phase(name, action, sync=True):
        start = sample()
        a, b = cpu()
        tick = time.monotonic()
        output = action()
        seconds = time.monotonic()-tick
        if sync:
            dio.flush(MOUNT, True)
        stop = time.monotonic()
        aa, bb = cpu()
        row["phases"][name] = dict(io=dio.delta(start, sample()), seconds=seconds,
                                   flushed_seconds=stop-tick, guest_cpu=aa-a, process_cpu=bb-b)
        return output
    def settle(label):
        phase("remount_" + label, remount, False)
        row["allocation"][label] = usage()
        row.setdefault("property_after_remount", {})[label] = w.prop(DB)
        if explicit:
            assert w.prop(DB) == "zstd"
    def drop():
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
    expected = json.loads(Path("/expected.json").read_text())
    def check(label, key):
        row["hashes"][label] = phase("verify_" + label, lambda: w.verify(DB,expected[key]))
    entries = w.source_entries(SRC)
    row["parent_inode_flags"]=inode_flags(DB.parent)
    if volume=="zstd_parent_m":
        probe=DB.parent/"inherit-control"
        w.create_file(probe,False)
        row["inherited_control_inode_flags"]=inode_flags(probe)
        assert row["inherited_control_inode_flags"] & 0x400
        probe.unlink()
        dio.flush(MOUNT,True)
    def materialize():
        row["property_before_sqlite"] = w.create_file(DB, explicit)
        row["db_inode_flags_before_backup"]=inode_flags(DB)
        if volume=="zstd_parent_m" and not explicit:
            assert row["db_inode_flags_before_backup"] & 0x400
        w.backup(SRC, DB)
    phase("materialize", materialize)
    settle("materialized")
    check("materialized","initial")
    drop()
    phase("cold_idle",lambda:w.idle(DB))
    phase("warm_idle",lambda:w.idle(DB))
    drop()
    cold = phase("cold_query",lambda:w.query(DB))
    warm = phase("warm_query",lambda:w.query(DB))
    assert cold == warm == expected["query"]
    row["query_sha256"] = cold
    drop()
    row["hot_journal_bytes"] = phase("crash_writer",crash)
    settle("crashed")
    assert Path(str(DB) + "-journal").exists()
    phase("recover",resume)
    settle("recovered")
    check("recovered","initial")
    drop()
    def updates():
        with closing(w.connect(DB)) as c:
            w.update(c)
    phase("random_updates", updates)
    settle("updated")
    check("updated","updated")
    drop()
    phase("main_root_reindex",lambda:w.reindex(DB, entries))
    settle("reindexed")
    check("reindexed","reindexed")
    drop()
    phase("full_rebuild",lambda:w.rebuild(DB,explicit))
    settle("rebuilt")
    check("rebuilt","reindexed")
    assert DB.stat().st_mode & 0o777 == 0o600
    row["logical_db_bytes"] = DB.stat().st_size
    if args.get("fallback") == "1":
        tmp = Path("/tmp/ext4-fallback.sqlite3")
        applied = w.create_file(tmp,True,allow_unsupported=True)
        assert applied == {"fallback_errno":w.errno.EOPNOTSUPP}
        w.backup(SRC,tmp)
        row["ext4_fallback"] = {**applied,"verified":w.verify(tmp,expected["initial"])}
    return row


if __name__=="__main__":
    try:
        print("RESULT " + json.dumps(guest()),flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        LIB.reboot(0x4321fedc)
