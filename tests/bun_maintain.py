"""Exercise opt-in Bun output sharing through the native maintain command on Btrfs."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import random
import sqlite3
import struct
import subprocess
import tempfile

PACKAGE = Path("node_modules/.bun/package@1/node_modules/package")
SIZE = 128 << 10


def fiemap(path):
    data = bytearray(32 + 56 * 32)
    struct.pack_into("=QQIIII", data, 0, 0, (1 << 64) - 1, 1, 0, 32, 0)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOATIME), "rb") as handle:
        fcntl.ioctl(handle, 0xC020660B, data, True)
    count = struct.unpack_from("=I", data, 20)[0]
    assert 0 < count < 32, (path, count)
    extents = []
    for index in range(count):
        logical, physical, length, _, _, flags = struct.unpack_from("=QQQQQI", data, 32 + index * 56)
        assert physical and not flags & ~0x2001, (path, flags)
        extents.append((logical, physical, length))
    return extents


def metadata(path):
    st = path.lstat()
    return (st.st_ino, st.st_mode, st.st_nlink, st.st_uid, st.st_gid,
            st.st_size, st.st_atime_ns, st.st_mtime_ns, st.st_ctime_ns)


def write(path, data):
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def test(root, binary):
    home, state, source, target, third = (
        root / name for name in ("home", "state", "main", "linked", "third")
    )
    home.mkdir()
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": "/usr/bin:/bin",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C"}

    def run(*args, opted_in=False):
        job_env = env | ({"STRATA_BUN_OUTPUTS": "1"} if opted_in else {})
        job = subprocess.run(args, env=job_env, capture_output=True, text=True, timeout=30)
        assert job.returncode == 0, (args, job.returncode, job.stderr, job.stdout)
        return job.stdout

    def git(directory, *args):
        return run("git", "-C", directory, "-c", "user.name=Fixture",
                   "-c", "user.email=fixture@example.invalid", *args)

    run("git", "init", "-qb", "main", source)
    (source / ".gitignore").write_text("node_modules/\n")
    git(source, "add", ".gitignore")
    git(source, "commit", "-qm", "Ignore local dependencies")
    git(source, "worktree", "add", "-qb", "linked", target)
    git(source, "worktree", "add", "-qb", "third", third)
    for tree in (source, target, third):
        (tree / PACKAGE).mkdir(parents=True)
    rng = random.Random(878)
    payload = rng.randbytes(SIZE)
    other = rng.randbytes(SIZE)
    a, b, c = (tree / PACKAGE for tree in (source, target, third))
    for dep in (a, b):
        for name in ("equal", "different", "hard", "symlink", "missing", "short", "mode"):
            write(dep / name, payload[:1024] if name == "short" else payload)
    write(b / "different", other)
    write(b / "missing", payload + b"different size")
    (b / "mode").chmod(0o4755)
    outside = root / "outside"
    (b / "hard").rename(outside)
    os.link(outside, b / "hard")
    (b / "symlink").unlink()
    (b / "symlink").symlink_to(outside)
    (b / "directory").symlink_to(a, target_is_directory=True)
    (a / "linked-package").symlink_to(c, target_is_directory=True)
    (b / "gone").symlink_to(root / "absent")
    write(a / "gone", payload)
    write(b / "peers-only", payload)
    write(c / "peers-only", payload)
    # Force suspension between readdir calls even with few eligible files.
    for i in range(650):
        (b / f"filler-{i}").symlink_to(root / "absent")

    initial_equal = [fiemap(a / "equal"), fiemap(b / "equal")]
    assert initial_equal[0] != initial_equal[1]
    initial_peer_maps = [fiemap(b / "peers-only"), fiemap(c / "peers-only")]
    assert initial_peer_maps[0] != initial_peer_maps[1]
    untouched = {p: fiemap(p) for p in (
        a / "different", b / "different", a / "hard", outside, a / "gone",
        a / "symlink", a / "missing", b / "missing", a / "mode", b / "mode",
    )}

    watched = {p: metadata(p) for p in (
        *untouched, a / "equal", b / "equal", b / "peers-only", c / "peers-only",
        b / "hard", b / "symlink", b / "directory",
    )}

    run(binary, "register", source)
    off = json.loads(run(binary, "maintain"))
    assert "bun_outputs" not in off
    assert [fiemap(a / "equal"), fiemap(b / "equal")] == initial_equal
    database, = state.rglob("*-v4.sqlite3")

    with sqlite3.connect(database) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='bun_cursor'").fetchone()

    def cursor():
        with sqlite3.connect(database) as db:
            result = db.execute("SELECT state FROM bun_cursor").fetchone()
            return result[0] if result else None

    def expire_cooldown():
        # Advance the schedule without waiting an hour or changing the host clock.
        with sqlite3.connect(database) as db:
            db.execute("UPDATE bun_cursor SET next_scan=0")

    def maintain():
        report = json.loads(run(binary, "maintain", opted_in=True))["bun_outputs"]
        assert report["directory_operations"] <= 512
        assert report["files_checked"] <= 64
        assert report["bytes_submitted"] + report["bytes_skipped_mapped_shared"] <= 16 << 20
        saved = cursor()
        assert (saved is not None) == report["limited"], report
        if saved:
            assert 0 < len(saved) <= 64 << 10
        return report

    def sweep():
        reports = []
        for _ in range(20):
            reports.append(maintain())
            if not reports[-1]["limited"]:
                return reports
        raise AssertionError("sweep did not finish")

    first_pass = maintain()
    assert first_pass["limited"]
    saved = cursor()
    disabled = json.loads(run(binary, "maintain"))
    assert "bun_outputs" not in disabled and cursor() == saved
    initial = [first_pass, *sweep()]
    assert len(initial) > 1
    assert sum(row["bytes_accepted"] for row in initial) == SIZE * 2, initial
    assert fiemap(a / "equal") == fiemap(b / "equal")
    assert fiemap(b / "peers-only") == fiemap(c / "peers-only")
    idle = maintain()
    assert not any(idle.values()), idle
    expire_cooldown()
    repeated = sweep()
    assert sum(row["bytes_accepted"] for row in repeated) == 0, repeated
    assert sum(row["bytes_skipped_mapped_shared"] for row in repeated) == SIZE * 2, repeated
    assert {p: fiemap(p) for p in untouched} == untouched
    assert {p: metadata(p) for p in watched} == watched
    assert (b / "hard").stat().st_nlink == 2
    assert (b / "symlink").readlink() == outside
    assert (b / "directory").readlink() == a
    assert outside.read_bytes() == payload
    assert (b / "different").read_bytes() == other
    assert (b / "missing").read_bytes() == payload + b"different size"
    assert (b / "short").read_bytes() == payload[:1024]
    assert (b / "mode").stat().st_mode & 0o7000 == 0o4000

    # In-place edits preserve the inode and exercise filesystem CoW.
    edit_path = b / "equal"
    inode = edit_path.stat().st_ino
    with edit_path.open("r+b") as handle:
        handle.seek(8192)
        handle.write(b"edited")
        handle.flush()
        os.fsync(handle.fileno())
    expected = payload[:8192] + b"edited" + payload[8198:]
    write(b / "late-arrival", other)
    write(c / "late-arrival", other)
    assert not any(maintain().values())
    assert fiemap(b / "late-arrival") != fiemap(c / "late-arrival")
    expire_cooldown()
    edited = sweep()
    assert sum(row["bytes_accepted"] for row in edited) == SIZE, edited
    assert fiemap(b / "late-arrival") == fiemap(c / "late-arrival")
    assert edit_path.stat().st_ino == inode
    assert edit_path.read_bytes() == expected
    assert (a / "equal").read_bytes() == payload
    assert all(git(tree, "status", "--porcelain") == "" for tree in (source, target, third))
    # Exercise both secondary limits without relying on the number of walked
    # directories. New independent copies arrive during the cooldown.
    large = rng.randbytes(3 << 20)
    for name, data in [(f"large-{i}", large) for i in range(6)] + [
        (f"small-{i}", payload[:SIZE // 2]) for i in range(65)
    ]:
        write(a / name, data)
        write(b / name, data)
    assert not any(maintain().values())
    expire_cooldown()
    bounded = sweep()
    assert sum(row["bytes_accepted"] for row in bounded) == 6 * len(large) + 65 * SIZE // 2
    assert any(row["files_checked"] == 64 for row in bounded), bounded
    assert any(15 << 20 <= row["bytes_accepted"] <= 16 << 20 for row in bounded), bounded
    return {"initial": initial, "repeated": repeated, "edited": edited,
            "bounded": bounded, "verified": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="strata-bun-", dir=args.parent.resolve()) as directory:
        print(json.dumps(test(Path(directory), args.binary.resolve(strict=True)), indent=2))
