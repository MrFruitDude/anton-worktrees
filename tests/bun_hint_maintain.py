"""Check Bun donor hints against sparse peers, stale state, and real Btrfs."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import subprocess
import tempfile

from bun_maintain import PACKAGE, SIZE, fiemap, write

MAX_HINTS = 8192


def test(root, binary):
    home, state, main = (root / name for name in ("home", "state", "main"))
    home.mkdir()
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": "/usr/bin:/bin",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C"}

    def run(*args, enabled=False):
        proc = subprocess.run(args, env=env | ({"STRATA_BUN_OUTPUTS": "1"} if enabled else {}),
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode == 0 and "skipped" not in proc.stderr, (args, proc.stderr)
        return proc.stdout

    def git(*args):
        return run("git", "-C", main, "-c", "user.name=Fixture",
                   "-c", "user.email=fixture@example.invalid", *args)

    run("git", "init", "-qb", "main", main)
    (main / ".gitignore").write_text("node_modules/\n")
    git("add", ".gitignore")
    git("commit", "-qm", "Fixture")
    peers = [root / f"worktree-{i}" for i in range(1, 10)]
    for i, peer in enumerate(peers, 1):
        git("worktree", "add", "-qb", f"fixture-{i}", peer)
    for tree in (main, *peers):
        (tree / PACKAGE).mkdir(parents=True)
    a, removed, middle, b = (tree / PACKAGE for tree in (main, peers[0], peers[4], peers[-1]))
    rng = random.Random(131)
    payload, different = rng.randbytes(SIZE), rng.randbytes(SIZE)
    for path, content in (
        (a / "distant", payload), (middle / "distant", different), (b / "distant", payload),
        (removed / "stale", different), (a / "hardlink", payload), (a / "symlink", payload),
    ):
        write(path, content)
    outside = root / "outside"
    write(outside, different)
    (b / "hardlink").hardlink_to(outside)
    (b / "symlink").symlink_to(outside)
    unrelated = root / "unrelated"
    write(unrelated, payload)
    link = b / "nested"
    link.symlink_to(a, target_is_directory=True)

    run(binary, "register", main)
    assert "bun_outputs" not in json.loads(run(binary, "maintain"))
    database, = state.rglob("*-v4.sqlite3")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='bun_hints'").fetchone() is None

    def sweep():
        passes = []
        for _ in range(20):
            result = json.loads(run(binary, "maintain", enabled=True))
            report = result["bun_outputs"]
            assert report["directory_operations"] <= 512 and report["files_checked"] <= 64
            assert report["donor_checks"] <= 4 * report["files_checked"]
            assert report["hints_added"] <= report["files_checked"]
            assert report["bytes_submitted"] + report["bytes_skipped_mapped_shared"] <= 16 << 20
            passes.append(report)
            if not result["limited"]:
                return passes
        raise AssertionError("sweep did not finish")

    def expire():
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE bun_cursor SET next_scan=0")

    assert fiemap(a / "distant") != fiemap(b / "distant")
    outside_map = fiemap(outside)
    unequal_map = fiemap(middle / "distant")
    first = sweep()
    assert sum(row["hint_matches"] for row in first) == 1, first
    assert sum(row["bytes_accepted"] for row in first) == SIZE, first
    assert fiemap(a / "distant") == fiemap(b / "distant")
    assert fiemap(middle / "distant") == unequal_map
    assert fiemap(outside) == outside_map and outside.read_bytes() == different
    assert (b / "hardlink").stat().st_nlink == 2 and (b / "symlink").readlink() == outside
    assert link.readlink() == a and unrelated.read_bytes() == payload

    key = hashlib.sha256(str(PACKAGE / "stale").encode()).digest()
    with closing(sqlite3.connect(database)) as db:
        old_id, = db.execute("SELECT id FROM bun_hints WHERE path_hash=?", [key]).fetchone()
    git("worktree", "remove", "--force", peers[0])
    write(b / "stale", different)
    stale_map = fiemap(b / "stale")
    expire()
    stale = sweep()
    assert sum(row["bytes_accepted"] for row in stale) == 0, stale
    assert fiemap(b / "stale") == stale_map
    assert (b / "stale").read_bytes() == different

    # Seed just the advisory cache at its limit, then let native maintain
    # insert and evict. No payload or Git data is fabricated for these hints.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM bun_hints WHERE id<>?", [old_id])
        db.executemany(
            "INSERT INTO bun_hints(path_hash,size,donor) VALUES(?,?,?)",
            [(i.to_bytes(32, "big"), SIZE, b"worktrees/removed") for i in range(MAX_HINTS - 1)],
        )
        assert db.execute("SELECT count(*) FROM bun_hints").fetchone() == (MAX_HINTS,)
    write((peers[-2] / PACKAGE) / "adjacent", payload)
    write(b / "adjacent", payload)
    expire()
    evicted = sweep()
    assert sum(row["bytes_accepted"] for row in evicted) >= SIZE, evicted
    assert fiemap((peers[-2] / PACKAGE) / "adjacent") == fiemap(b / "adjacent")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT count(*) FROM bun_hints").fetchone()[0] <= MAX_HINTS
        assert db.execute("SELECT 1 FROM bun_hints WHERE id=?", [old_id]).fetchone() is None

    run(binary, "unregister", main)
    before = database.read_bytes()
    assert run(binary, "maintain", enabled=True) == ""
    assert database.read_bytes() == before
    assert git("status", "--porcelain") == ""
    return {"sparse": first, "stale": stale, "evicted": evicted, "verified": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="strata-hints-", dir=args.parent.resolve()) as directory:
        print(json.dumps(test(Path(directory), args.binary.resolve(strict=True)), indent=2))
