#!/usr/bin/env python3
"""Share equal ranges in registered Git worktrees on Btrfs."""
import argparse
from contextlib import closing, contextmanager
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import subprocess
import time

FIDEDUPERANGE = 0xC0189436
CHUNK = 8 * 1024 * 1024
DEFAULT_FILES = 2000
DEFAULT_BYTES = 128 * 1024 * 1024
REFRESH_SECONDS = 24 * 60 * 60
NOFOLLOW = os.O_NOFOLLOW | os.O_NONBLOCK
MISSING = {errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EXDEV, errno.EACCES, errno.EPERM,
           errno.ESTALE, errno.EAGAIN}
UNAVAILABLE = {errno.EACCES, errno.EAGAIN, errno.EBUSY, errno.EINVAL, errno.EOPNOTSUPP, errno.EPERM,
               errno.ESTALE, errno.ETXTBSY, errno.EXDEV, errno.ENOTTY}
REQUEST = struct.Struct("=QQHHIqQQiI")
LIBC = ctypes.CDLL(None, use_errno=True)
OPENAT2 = 437
RESOLVE_NO_XDEV = 1
RESOLVE_NO_SYMLINKS = 4
RESOLVE_BENEATH = 8

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots(root BLOB PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root BLOB NOT NULL REFERENCES roots(root) ON DELETE CASCADE,
    path BLOB NOT NULL,
    mode BLOB NOT NULL,
    blob BLOB NOT NULL,
    pending INTEGER NOT NULL DEFAULT 1,
    donor INTEGER,
    offset INTEGER NOT NULL DEFAULT 0,
    stamp TEXT,
    UNIQUE(root, path)
);
CREATE INDEX IF NOT EXISTS pending_files ON files(id) WHERE pending=1;
CREATE INDEX IF NOT EXISTS donors ON files(path, mode, blob, id);
CREATE TABLE IF NOT EXISTS last_refresh(time REAL NOT NULL);
"""
HAS_OLDER_DONOR = """
EXISTS (SELECT 1 FROM files AS candidate
        WHERE candidate.path=files.path AND candidate.mode=files.mode
          AND candidate.blob=files.blob AND candidate.id<files.id)
"""
INSERT_FILE = """
INSERT INTO files(root, path, mode, blob, pending)
VALUES (?1, ?2, ?3, ?4, EXISTS (SELECT 1 FROM files WHERE path=?2 AND mode=?3 AND blob=?4))
"""


def prune_pending(db):
    # The donor index answers this with a covering seek. Donor-only rows
    # remain available as donors and never consume a file check.
    db.execute(f"""UPDATE files SET pending=0, donor=NULL, offset=0, stamp=NULL
                   WHERE pending=1 AND NOT {HAS_OLDER_DONOR}""")


def git_args(repo, *args):
    return ["git", "--no-optional-locks", "-C", os.fspath(repo), *args]


def git(repo, *args):
    return subprocess.check_output(git_args(repo, *args), stderr=subprocess.DEVNULL)


def registered(repo):
    fields = git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0")
    return [item[9:] for item in fields if item.startswith(b"worktree ")]


def tracked(root, index):
    """Stream regular, resolved index entries without reading working files."""
    env = dict(os.environ, GIT_INDEX_FILE=os.fsdecode(index))
    with subprocess.Popen(git_args(root, "ls-files", "--stage", "-z"), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as process:
        remaining = b""
        for chunk in iter(lambda: process.stdout.read(65536), b""):
            *rows, remaining = (remaining + chunk).split(b"\0")
            for row in rows:
                head, sep, name = row.partition(b"\t")
                fields = head.split()
                if (sep and len(fields) == 3 and fields[2] == b"0"
                        and fields[0] in (b"100644", b"100755")
                        and all(part not in (b"", b".", b"..", b".git") for part in name.split(b"/"))):
                    yield root, name, fields[0], fields[1]
        if process.wait():
            raise subprocess.CalledProcessError(process.returncode, process.args)


def identity(info):
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
        return next(line.split()[1] for line in info if line.startswith(b"mnt_id:"))


def mount_type(mount):
    with open("/proc/self/mountinfo", "rb") as info:
        return next((line.split(b" - ", 1)[1].split()[0] for line in info
                     if line.split(b" ", 1)[0] == mount), None)


@contextmanager
def root_fd(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno not in MISSING:
            raise
        yield None
    else:
        try:
            yield fd
        finally:
            os.close(fd)


def root_stamp(fd):
    info = os.fstat(fd)
    return mount_id(fd), info.st_dev, info.st_ino, info.st_uid


def index_path(root, fd, common):
    """Accept the standard main or linked Git administrative directory."""
    try:
        marker = os.stat(b".git", dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(marker.st_mode):
            git_dir = os.path.join(root, b".git")
        elif stat.S_ISREG(marker.st_mode):
            git_fd = os.open(b".git", os.O_RDONLY | NOFOLLOW | os.O_NOATIME, dir_fd=fd)
            with os.fdopen(git_fd, "rb") as git_file:
                data = git_file.read(65536).removesuffix(b"\n")
            if not data.startswith(b"gitdir: "):
                return None
            git_dir = os.path.normpath(os.path.join(root, data[8:]))
        else:
            return None
        if git_dir != common and os.path.dirname(git_dir) != os.path.join(common, b"worktrees"):
            return None
        index = os.path.join(git_dir, b"index")
        info = os.stat(index, follow_symlinks=False)
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
            return index, identity(info)
    except OSError as error:
        if error.errno not in MISSING:
            raise
    return None


def open_path(root, relative):
    """Pin a path on the root mount before checking its inode type or opening data."""
    flags = os.O_PATH | os.O_CLOEXEC
    how = (ctypes.c_uint64 * 3)(flags, 0, RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV)
    fd = LIBC.syscall(OPENAT2, root, ctypes.c_char_p(relative), ctypes.byref(how), ctypes.sizeof(how))
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return fd


@contextmanager
def file_fd(root, stamp, relative):
    with root_fd(root) as directory:
        path_fd = fd = None
        try:
            if directory is not None and root_stamp(directory) == stamp:
                path_fd = open_path(directory, relative)
                info = os.fstat(path_fd)
                if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and info.st_dev == stamp[1] and info.st_nlink == 1):
                    fd = os.open(f"/proc/self/fd/{path_fd}", os.O_RDONLY | os.O_NOATIME | os.O_NONBLOCK)
        except OSError as error:
            if error.errno not in MISSING:
                raise
        finally:
            if path_fd is not None:
                os.close(path_fd)
    try:
        yield fd
    finally:
        if fd is not None:
            os.close(fd)


def deduplicate(first, second, offset, length):
    """Return the byte count reported by one kernel comparison."""
    request = bytearray(REQUEST.pack(offset, length, 1, 0, 0, second, offset, 0, 0, 0))
    try:
        fcntl.ioctl(first, FIDEDUPERANGE, request, True)
    except OSError as error:
        if error.errno in UNAVAILABLE:
            return 0
        raise
    *_, accepted, status, _ = REQUEST.unpack(request)
    return accepted if status == 0 else 0


def jobs(db, roots, refresh, max_indexes):
    reindexed = 0
    limited = False
    if refresh:
        db.execute(f"""UPDATE files SET pending={HAS_OLDER_DONOR},
                       donor=NULL, offset=0, stamp=NULL""")
        db.execute("DELETE FROM last_refresh")
        db.execute("INSERT INTO last_refresh VALUES(?)", (time.time(),))
    known = dict(db.execute("SELECT root, signature FROM roots"))
    removed = known.keys() - roots.keys()
    db.executemany("DELETE FROM roots WHERE root=?", ((root,) for root in removed))
    donors_changed = bool(removed)
    for root, (stamp, index, index_stamp) in roots.items():
        signature = f"{stamp}:{index!r}:{index_stamp}"
        if known.get(root) == signature:
            continue
        if max_indexes is not None and reindexed >= max_indexes:
            limited = True
            break
        donors_changed |= root in known
        db.execute("DELETE FROM roots WHERE root=?", (root,))
        db.execute("INSERT INTO roots VALUES(?, ?)", (root, signature))
        db.executemany(INSERT_FILE, tracked(root, index))
        reindexed += 1
    if donors_changed:
        prune_pending(db)
    return reindexed, limited


def process_file(db, roots, job, result, max_bytes, block_size):
    file_id, root, path, mode, blob, old_donor, old_offset, old_stamp = job
    donors = db.execute(
        """SELECT id, root FROM files
           WHERE path=? AND mode=? AND blob=? AND id<? ORDER BY id LIMIT 4""",
        (path, mode, blob, file_id),
    ).fetchall()
    if not donors:
        return True
    with file_fd(root, roots[root][0], path) as destination:
        if destination is None:
            return True
        dest = os.fstat(destination)
        for donor_id, source_root in donors:
            with file_fd(source_root, roots[source_root][0], path) as source:
                if source is None:
                    continue
                src = os.fstat(source)
                if (src.st_dev,src.st_ino) == (dest.st_dev,dest.st_ino) or src.st_size != dest.st_size:
                    continue
                stamp = f"{identity(src)}:{identity(dest)}"
                if old_donor == donor_id and old_offset and old_stamp != stamp:
                    continue
                offset = old_offset if old_donor == donor_id else 0
                while offset < dest.st_size:
                    budget = max_bytes - result["bytes_submitted"]
                    remaining = dest.st_size - offset
                    length = min(CHUNK, remaining, budget)
                    if length < remaining:
                        length -= length % block_size
                    if length == 0:
                        db.execute("UPDATE files SET donor=?, offset=?, stamp=? WHERE id=?",
                                   (donor_id, offset, stamp, file_id))
                        return False
                    result["bytes_submitted"] += length
                    accepted = deduplicate(source, destination, offset, length)
                    if accepted == 0:
                        break
                    result["bytes_accepted"] += accepted
                    offset += accepted
                else:
                    return True
    return True


def scan(repo, max_files=DEFAULT_FILES, max_bytes=DEFAULT_BYTES, state_dir=None, *, refresh=False, max_indexes=None):
    """Run one bounded slice; accepted range bytes may already have been shared."""
    if max_files < 1 or max_bytes < 1:
        raise ValueError("file and byte budgets must be positive")
    repo = Path(repo).resolve(strict=True)
    result = dict(worktrees=0, reindexed_worktrees=0, files_checked=0, bytes_submitted=0,
                  bytes_accepted=0, limited=False, status="idle")
    if os.uname().sysname != "Linux" or os.uname().machine not in {"x86_64", "aarch64"}:
        return dict(result, status="unsupported_platform")
    with root_fd(repo) as fd:
        if fd is None:
            raise ValueError("path is not a readable worktree directory")
        reference = root_stamp(fd)
        if mount_type(reference[0]) != b"btrfs":
            return dict(result, status="unsupported_filesystem")
        try:
            os.close(open_path(fd, b"."))
        except OSError as error:
            if error.errno in {errno.ENOSYS, errno.EINVAL, errno.EPERM}:
                return dict(result, status="unsupported_kernel")
            raise
        block_size = os.fstatvfs(fd).f_frsize
    if max_bytes < block_size:
        raise ValueError(f"byte budget must be at least the filesystem block size ({block_size})")
    if git(repo, "rev-parse", "--is-inside-work-tree").strip() != b"true":
        raise ValueError("path is not inside a Git worktree")
    common = os.fsencode(Path(os.fsdecode(git(repo, "rev-parse", "--path-format=absolute",
                                              "--git-common-dir").removesuffix(b"\n"))).resolve())
    roots = {}
    for path in registered(repo):
        with root_fd(path) as fd:
            if fd is None:
                continue
            stamp = root_stamp(fd)
            if stamp[0] != reference[0] or stamp[3] != os.getuid():
                continue
            index = index_path(path, fd, common)
            if index is not None:
                roots[path] = (stamp, *index)
    result["worktrees"] = len(roots)
    if len(roots) < 2:
        return result
    cache = Path(state_dir or os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    cache = cache / "strata-worktree-worker"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = cache.lstat()
    if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid() or folder.st_mode & 0o077:
        raise PermissionError("worker state directory must be private and user-owned")
    key = hashlib.sha256(common).hexdigest()
    lock = os.open(cache / (key + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return dict(result, status="busy")
        with closing(sqlite3.connect(cache / (key + "-v2.sqlite3"))) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(SCHEMA)
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                # Migrate legacy queues once, including partially processed
                # databases. No index rebuild or schema change is needed.
                prune_pending(db)
                db.execute("PRAGMA user_version=1")
            last = db.execute("SELECT time FROM last_refresh").fetchone()
            pending = db.execute("SELECT 1 FROM files WHERE pending=1 LIMIT 1").fetchone()
            refresh_due = last is None or time.time() - last[0] >= REFRESH_SECONDS
            if max_indexes is not None and max_indexes<1:raise ValueError("max_indexes must be positive")
            result["reindexed_worktrees"], result["limited"] = jobs(
                db, roots, not pending and (refresh or refresh_due), max_indexes
            )
            pending = db.execute(
                """SELECT id, root, path, mode, blob, donor, offset, stamp
                   FROM files WHERE pending=1 ORDER BY id LIMIT ?""", (max_files + 1,)
            ).fetchall()
            for job in pending[:max_files]:
                result["files_checked"] += 1
                if not process_file(db, roots, job, result, max_bytes, block_size):
                    result["limited"] = True
                    break
                db.execute("UPDATE files SET pending=0, donor=NULL, offset=0, stamp=NULL WHERE id=?", (job[0],))
            result["limited"] |= len(pending) > max_files
            if pending or result["limited"]:
                result["status"] = "limited" if result["limited"] else "complete"
        return result
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("--max-files", type=int, default=DEFAULT_FILES)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_BYTES)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    print(json.dumps(scan(args.repo, args.max_files, args.max_bytes, args.state_dir,
                          refresh=args.refresh)))


if __name__ == "__main__":
    main()
