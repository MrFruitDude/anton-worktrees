"""PID 1 for a disposable mixed-extent Bun trial."""

import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import stat
import struct
import subprocess
import time
import traceback

import device_io as dio

LIB = ctypes.CDLL(None, use_errno=True)
ROOT = Path("/fixture")
DISK = b"/dev/vdb"
SIZE = 66_123_120
WINDOW = 4 << 20
BUDGET = 16 << 20
COMPRESSION = b"compress-force=zstd:3"
PACKAGE = Path("node_modules/.bun/package@1/node_modules/package/payload")
ENCODED = 0x8
SHARED = 0x2000


def mount(device, target, filesystem, flags=0, options=None):
    if LIB.mount(device, os.fsencode(target), filesystem, ctypes.c_ulong(flags), options):
        raise OSError(ctypes.get_errno(), f"mounting {device!r} at {target}")


def device_mount():
    mount(DISK, ROOT, b"btrfs", 1024, COMPRESSION)  # MS_NOATIME
    line, = (row for row in Path("/proc/self/mountinfo").read_text().splitlines()
             if row.split()[4] == str(ROOT))
    assert COMPRESSION.decode() in line.split()[-1].split(",")


def unmount():
    if LIB.umount(os.fsencode(ROOT)):
        raise OSError(ctypes.get_errno(), "vdb unmount")


def remount():
    dio.flush(ROOT, True)
    unmount()
    device_mount()


def capacity():
    filesystem, = Path("/sys/fs/btrfs").glob("*-*-*-*-*")
    allocation = filesystem / "allocation"
    values = {}
    for kind in ("data", "metadata", "system"):
        values[kind] = int((allocation / kind / "disk_used").read_text())
    return values | {"total": sum(values.values())}


def sample():
    used = [resource.getrusage(kind) for kind in (resource.RUSAGE_CHILDREN, resource.RUSAGE_SELF)]
    cpu = sum(row.ru_utime + row.ru_stime for row in used)
    busy = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:]))
    return (time.monotonic(), cpu, sum(busy[i] for i in (0, 1, 2, 5, 6)) / os.sysconf("SC_CLK_TCK"),
            dio.linux_stats(Path("/sys/block/vdb/stat").read_text()))


def delta(start, end):
    return {"wall_ms": round((end[0] - start[0]) * 1000, 3),
            "process_cpu_ms": round((end[1] - start[1]) * 1000, 3),
            "guest_busy_cpu_ms": round((end[2] - start[2]) * 1000, 3),
            "vdb": dio.delta(start[3], end[3])}


def command(*argv, env=None):
    proc = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    if proc.returncode:
        raise RuntimeError((argv, proc.returncode, proc.stderr[-2000:]))
    return proc.stdout


def save(path, chunks):
    with path.open("xb") as stream:
        for chunk in chunks:
            stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def calibration():
    control = ROOT / "counter-control"
    content = random.Random(7).randbytes(1 << 20)
    start = sample()
    save(control, [content])
    remount()
    flushed = sample()
    assert control.read_bytes() == content
    read = sample()
    wrote, read_cost = delta(start, flushed), delta(flushed, read)
    assert wrote["vdb"]["write_bytes"] >= len(content) and wrote["vdb"]["write_ops"] > 0
    assert read_cost["vdb"]["read_bytes"] >= len(content) and read_cost["vdb"]["read_ops"] > 0
    control.unlink()
    remount()
    return {"write_and_remount": wrote, "read": read_cost}


def by_kind(mappings, flags):
    return sum(min(start + length, SIZE) - start
               for start, _, length, actual in mappings if actual & flags)


def extents(path):
    n = 2048
    buf = bytearray(32 + n * 56)
    struct.pack_into("=QQIIII", buf, 0, 0, (1 << 64) - 1, 1, 0, n, 0)
    with path.open("rb") as stream:
        fcntl.ioctl(stream, 0xC020660B, buf, True)
    count = struct.unpack_from("=I", buf, 20)[0]
    assert 0 < count < n
    rows = [struct.unpack_from("=QQQ16xI", buf, 32 + i * 56) for i in range(count)]
    assert all(physical and not flags & ~(1 | ENCODED | SHARED) for _, physical, _, flags in rows)
    assert sum(min(start + length, SIZE) - start for start, _, length, _ in rows) == SIZE
    return rows


def physical_witness(mappings):
    return [(offset, addr, length) for offset, addr, length, _ in mappings]


def validate_layout(left, right, shared):
    maps = [extents(left), extents(right)]
    rows = [{"extents": len(mapping), "encoded_logical_bytes": by_kind(mapping, ENCODED),
             "shared_flag_logical_bytes": by_kind(mapping, SHARED)} for mapping in maps]
    assert all(0 < row["encoded_logical_bytes"] < SIZE for row in rows), rows
    if shared:
        assert physical_witness(maps[0]) == physical_witness(maps[1]), rows
        assert all(row["shared_flag_logical_bytes"] == SIZE for row in rows), rows
    else:
        assert all(row["shared_flag_logical_bytes"] == 0 for row in rows), rows
    return rows


def identity(path):
    s = path.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mode, s.st_uid, s.st_gid, s.st_nlink, s.st_mtime_ns, s.st_ctime_ns)


def inputs():
    generator = random.Random(20261129)
    for offset in range(0, SIZE, WINDOW):
        length = min(WINDOW, SIZE - offset)
        if offset // WINDOW % 2:
            yield generator.randbytes(length)
        else:
            page = b"export const payload = 'mixed_bun_fixture';\n" * 128
            yield (page * ((length + len(page) - 1) // len(page)))[:length]


def run():
    assert os.getpid() == 1 and Path("/large-bun-vm").is_file()
    mount(b"proc", "/proc", b"proc")
    mount(b"sysfs", "/sys", b"sysfs")
    if not Path(os.fsdecode(DISK)).exists():
        mount(b"devtmpfs", "/dev", b"devtmpfs")
    args = dict(value.split("=", 1) for value in Path("/proc/cmdline").read_text().split() if "=" in value)
    arm = args["arm"]
    cache = args.get("cache", "cold")
    assert cache in ("cold", "warm-install")
    assert args["root"] == "/dev/vda" and arm in ("baseline", "candidate")
    binary = f"/usr/bin/worker-{arm}"
    env = {"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "STRATA_HOME": str(ROOT / "state")}
    device_mount()
    counter_control = calibration()
    empty = capacity()
    started_setup = sample()
    repo = ROOT / "source"
    worktree = ROOT / "linked"
    command("git", "init", "-qb", "main", repo, env=env)
    (repo / ".gitignore").write_text("/node_modules/\n")
    (repo / "tracked").write_text("original\n")
    command("git", "-C", repo, "add", ".", env=env)
    command("git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Fixture", env=env)
    command("git", "-C", repo, "worktree", "add", "-qb", "linked", worktree, env=env)
    (worktree / "tracked").write_text("intentional dirty state\n")
    left, right = repo / PACKAGE, worktree / PACKAGE
    for path in (left, right):
        path.parent.mkdir(parents=True)
        save(path, inputs())
        path.chmod(0o755)
        assert path.stat().st_size == SIZE and path.stat().st_nlink == 1
    assert left.stat().st_ino != right.stat().st_ino
    command(binary, "register", repo, env=env)
    if cache == "cold":
        remount()
    else:
        # Charge the original fixture writes and flush them. Keep the page cache
        # left by normal installation and do not read payloads before maintenance.
        dio.flush(ROOT, True)
    before = capacity()
    setup_done = sample()
    before_maps = validate_layout(left, right, shared=False)
    # Read neither fixture file into cache before the maintenance phase.
    left_before, right_before = identity(left), identity(right)
    start = sample()
    passes = []
    for _ in range(8):
        begin = sample()
        result = json.loads(command(binary, "maintain", env=env | {"STRATA_BUN_OUTPUTS": "1"}))
        row = result["bun_outputs"]
        dio.flush(ROOT, True)
        passes.append({"worker": row, "cost": delta(begin, sample())})
        assert row["bytes_submitted"] <= BUDGET and row.get("large_max_window_bytes", 0) <= WINDOW
        if not row["limited"]:
            break
    else:
        raise AssertionError("sweep failed to complete")
    after_worker = sample()
    remount()
    after = capacity()
    settled = sample()
    expected = SIZE if arm == "candidate" else 0
    accepted = sum(row["worker"]["bytes_accepted"] for row in passes)
    assert accepted == expected, (accepted, expected, passes)
    assert identity(left) == left_before and identity(right) == right_before
    after_maps = validate_layout(left, right, shared=arm == "candidate")
    source_hash = hashlib.sha256()
    dirty_hash = hashlib.sha256()
    for idx, chunk in enumerate(inputs()):
        source_hash.update(chunk)
        dirty_hash.update(bytes((chunk[0] ^ 1,)) + chunk[1:] if idx == 0 else chunk)
    assert digest(left) == digest(right) == source_hash.hexdigest()
    before_edit = sample()
    with right.open("r+b") as file:
        before_byte = file.read(1)
        file.seek(0)
        file.write(bytes((before_byte[0] ^ 1,)))
        file.flush()
        os.fsync(file.fileno())
    remount()
    edited = capacity()
    after_edit = sample()
    assert digest(left) == source_hash.hexdigest() and digest(right) == dirty_hash.hexdigest()
    assert identity(left) == left_before
    assert identity(right)[:7] == right_before[:7]
    assert stat.S_IMODE(right.stat().st_mode) == 0o755
    assert command("git", "-C", repo, "status", "--porcelain", env=env) == ""
    assert command("git", "-C", worktree, "status", "--porcelain", env=env) == " M tracked\n"
    unmount()
    return {"arm": arm, "cache": cache, "position": int(args["position"]), "verified": True,
            "kernel": os.uname().release, "file_bytes": SIZE, "fixture_sha256": source_hash.hexdigest(),
            "edited_sha256": dirty_hash.hexdigest(), "counter_control": counter_control,
            "allocation": {"empty": empty, "before_maintenance": before, "after_maintenance": after,
                           "after_independent_edit": edited},
            "fiemap": {"before": before_maps, "after": after_maps},
            "maintenance_accepted_bytes": accepted, "maintain_passes": passes,
            "phases": {"setup": delta(started_setup, setup_done), "fixture_metadata_checks": delta(setup_done, start),
                       "maintenance": delta(start, after_worker), "settle_remount": delta(after_worker, settled),
                       "maintenance_through_remount": delta(start, settled),
                       "independent_edit_through_remount": delta(before_edit, after_edit),
                       "setup_through_maintenance_remount": delta(started_setup, settled)}}


if __name__ == "__main__":
    try:
        print("RESULT " + json.dumps(run()), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        LIB.reboot(0x4321fedc)
