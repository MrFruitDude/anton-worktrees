"""Queue-only SQLite workloads. Never opens Git worktrees or runs the live worker."""
from contextlib import closing
import errno
import hashlib
import os
from pathlib import Path
import random
import sqlite3
import subprocess

COUNTS = 78259
PROP = "btrfs.compression"
IDS = random.Random(198).sample(range(1, COUNTS + 1), 512)
LOOKUPS = random.Random(297).sample(range(1, COUNTS + 1), 256)
DONORS = "SELECT id,root FROM files WHERE path=? AND mode=? AND blob=? AND id<? ORDER BY id LIMIT 4"
PENDING = "SELECT id,root,path,mode,blob,donor,offset,stamp FROM files WHERE pending=1 ORDER BY id LIMIT 2048"
OLDER = "EXISTS(SELECT 1 FROM files x WHERE x.path=files.path AND x.mode=files.mode AND x.blob=files.blob AND x.id<files.id)"
INSERT = "INSERT INTO files(root,path,mode,blob,pending) VALUES(?,?,?,?,EXISTS(SELECT 1 FROM files WHERE path=? AND mode=? AND blob=?))"
COLS = ("roots", "files", "last_refresh", "sqlite_sequence")


def connect(path, ro=False):
    if ro:
        c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    else:
        c = sqlite3.connect(path.resolve().as_uri() + "?mode=rwc", uri=True)
    c.execute("PRAGMA foreign_keys=ON")
    return c


def backup(source, target):
    with closing(connect(source, True)) as src, closing(connect(target)) as dst:
        src.backup(dst)


def fingerprint(path):
    # SQLite shell hashes native type, length, value and row order. Include internal
    # sequence rows and rowids. Physical page layout is intentionally excluded.
    selects = ["SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name",
               "PRAGMA user_version", "PRAGMA application_id", "PRAGMA encoding"]
    selects += [f"SELECT rowid,* FROM {name} ORDER BY rowid" for name in COLS]
    sql = "SELECT hex(sha3_query('" + ";".join(selects) + "',256))"
    out = subprocess.check_output(["sqlite3", "-readonly", "-batch", path, sql], text=True).strip()
    assert len(bytes.fromhex(out)) == 32
    return out


def verify(path, expected):
    h = fingerprint(path)
    with closing(connect(path, True)) as c:
        assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
        assert c.execute("SELECT count(*) FROM files").fetchone() == (COUNTS,)
    if h != expected:
        raise ValueError(f"logical hash mismatch {h}, expected {expected}")
    return h


def create_file(path, explicit, allow_unsupported=False):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if explicit:
            try:
                os.setxattr(fd, PROP, b"zstd")
            except OSError as e:
                if not allow_unsupported or e.errno != errno.EOPNOTSUPP:
                    raise
                return {"fallback_errno": e.errno}
            assert os.getxattr(fd, PROP) == b"zstd"
        return {"property": prop(fd)}
    finally:
        os.close(fd)


def prop(path):
    try:
        return os.getxattr(path, PROP).decode()
    except OSError as e:
        if e.errno not in (errno.ENODATA, errno.EOPNOTSUPP):
            raise
        return None


def update(c):
    # Eight durable transactions, each recording 64 random interrupted-file offsets.
    for start in range(0, len(IDS), 64):
        with c:
            c.executemany("UPDATE files SET pending=1,offset=?,stamp=? WHERE id=?",
                          [(4096 * (i % 33 + 1), "queue-benchmark", i) for i in IDS[start:start + 64]])


def idle(path):
    for _ in range(16):
        with closing(connect(path)) as c:
            c.execute("BEGIN")
            assert c.execute("PRAGMA user_version").fetchone() == (2,)
            assert c.execute("SELECT time FROM last_refresh").fetchone()
            assert c.execute("SELECT EXISTS(SELECT 1 FROM files WHERE pending=1)").fetchone() == (0,)
            assert len(c.execute("SELECT root,signature FROM roots").fetchall()) == 13
            assert not c.execute(PENDING).fetchall()
            c.commit()


def query(path):
    h = hashlib.sha256()
    with closing(connect(path, True)) as c:
        for i in LOOKUPS:
            pathval, mode, blob = c.execute("SELECT path,mode,blob FROM files WHERE id=?", (i,)).fetchone()
            for donor, root in c.execute(DONORS, (pathval, mode, blob, i)):
                h.update(donor.to_bytes(8, "big") + root)
    return h.hexdigest()


def source_entries(source):
    with closing(connect(source, True)) as src:
        roots = [(root, sig) for root, sig in src.execute("SELECT root,signature FROM roots")
                 if root.endswith(b"/source")]
        (root, signature), = roots
        entries = src.execute("SELECT path,mode,blob FROM files WHERE root=? ORDER BY path", (root,)).fetchall()
    assert len(entries) == 6022
    return root, signature, entries


def reindex(db, entries):
    root, signature, rows = entries
    with closing(connect(db)) as c, c:
        c.execute("DELETE FROM roots WHERE root=?", (root,))
        c.execute("INSERT INTO roots VALUES(?,?)", (root, signature))
        c.executemany(INSERT, [(root, *r, *r) for r in rows])
        c.execute("UPDATE files SET pending=0,donor=NULL,offset=0,stamp=NULL WHERE pending=1 AND NOT " + OLDER)


def rebuild(path, explicit):
    tmp = path.with_suffix(".new")
    create_file(tmp, explicit)
    with closing(connect(tmp)) as c:
        c.execute("ATTACH DATABASE ? AS old", (path.resolve().as_uri()+"?mode=ro",))
        schemas = c.execute("SELECT type,sql FROM old.sqlite_schema WHERE sql IS NOT NULL AND name!='sqlite_sequence' ORDER BY rowid").fetchall()
        with c:
            for _, sql in schemas:
                c.execute(sql)
            for table in COLS:
                c.execute(f"DELETE FROM main.{table}")
                c.execute(f"INSERT INTO main.{table}(rowid,{','.join(r[1] for r in c.execute(f'PRAGMA old.table_info({table})'))}) SELECT rowid,* FROM old.{table} ORDER BY rowid")
            c.execute("PRAGMA main.user_version=2")
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
