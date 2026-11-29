"""Resume a real RC5 partial file with a second native executable."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import tempfile

BUDGET = 128 << 20
TAIL = 33 << 10


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def snapshot(state):
    db, = state.rglob("*.sqlite3")
    with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True) as conn:
        return conn.execute("SELECT donor, offset, stamp FROM files WHERE pending=1 ORDER BY id").fetchall()


def verify(root, before, after):
    state, source, linked = (root / name for name in ("state", "source", "linked"))
    env = dict(HOME=str(root), STRATA_HOME=str(state), PATH=os.defpath, LANG="C",
               STRATA_REAL_GIT="/usr/bin/git", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def run(*args):
        return subprocess.check_output(args, env=env, text=True)
    run("git", "init", "-qb", "main", source)
    payload = source / "data"
    # The repeated block keeps the Git object small while Git creates regular files.
    block = random.Random(17).randbytes(1 << 16)
    with payload.open("wb") as file:
        for _ in range(BUDGET // len(block)):
            file.write(block)
        file.write(block[:TAIL])
    run("git", "-C", source, "add", "data")
    run("git", "-C", source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "large file")
    run("git", "-C", source, "worktree", "add", "-q", "--detach", linked)
    target = linked / "data"
    initial = sha(payload)
    inode = target.stat().st_ino
    run(before, "register", source)
    first = json.loads(run(before, "maintain"))
    rows = snapshot(state)
    assert len(rows) == 1 and rows[0][0] is not None and rows[0][2]
    assert first["bytes_accepted"] == BUDGET and first["status"] == "limited", first
    assert rows[0][1] == BUDGET
    second = json.loads(run(after, "maintain"))
    assert second["bytes_accepted"] == TAIL and second["status"] == "complete", second
    assert second["reindexed_worktrees"] == 0 and not snapshot(state)
    assert initial == sha(target) == sha(payload)
    assert inode == target.stat().st_ino and not run("git", "-C", linked, "status", "--porcelain")
    with target.open("r+b") as file:
        file.seek(BUDGET - 1)
        file.write(b"changed across resume boundary")
    assert run("git", "-C", linked, "status", "--porcelain") == " M data\n"
    assert sha(payload) == initial and sha(target) != initial
    return dict(versions=[run(b, "--version").strip() for b in (before, after)],
                binary_sha256=[sha(b) for b in (before, after)], filesystem="Btrfs",
                first_report=first, resumed_report=second, persisted_offset=rows[0][1],
                persisted_identity_present=True, original_sha256=initial, cleared_pending=True,
                stable_inode=True, native_edit_isolated=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "scratch"):
        p.add_argument("--"+key, type=Path, required=True)
    a = p.parse_args()
    assert shutil.which("git", path=os.defpath)
    with tempfile.TemporaryDirectory(dir=a.scratch.resolve(), prefix="anton-resume-") as tmp:
        print(json.dumps(verify(Path(tmp), a.before.resolve(), a.after.resolve()), indent=2))
