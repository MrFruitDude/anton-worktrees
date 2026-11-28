"""Verify the installed commands alternate safely across the compact queue format."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile


def run_test(root, old, new):
    state = root / "state"
    repo = root / "source"
    dest = root / "linked worktree"
    moved = root / "moved checkout"
    env = dict(HOME=str(root), PATH="/usr/bin:/bin", LC_ALL="C", STRATA_HOME=str(state),
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    def call(*args):
        return subprocess.run(args, env=env, capture_output=True, text=True, check=True).stdout
    def git(at, *args):
        return call("git", "-C", at, "-c", "user.name=fixture", "-c",
                    "user.email=fixture@example.invalid", *args)
    def scan(binary):
        return json.loads(call(binary, "maintain"))
    call("git","init","-qb","main",repo)
    payload=b"0123456789abcdef" * 8192
    (repo/"payload").write_bytes(payload)
    git(repo,"add","payload")
    git(repo,"commit","-qm","fixture")
    git(repo,"worktree","add","-q","--detach",dest)
    call(new,"register",repo)
    assert scan(new)["bytes_accepted"]==len(payload)
    compact,=state.rglob("*-v3.sqlite3")
    def keys():
        with sqlite3.connect(f"file:{compact}?mode=ro",uri=True) as db:
            return sorted(k for k, in db.execute("SELECT root FROM roots"))
    before=keys()
    assert before[0]==b'' and len(before)==2 and before[1].startswith(b'worktrees/')
    git(repo,"worktree","move",dest,moved)
    assert not scan(new)["limited"] and keys()==before
    assert (moved/"payload").read_bytes()==payload
    snapshot=hashlib.sha256(compact.read_bytes()).digest()
    # The old binary creates its own queue. New builds resume this legacy queue.
    assert scan(old)["reindexed_worktrees"]==2
    resumed=scan(new)
    assert not resumed["reindexed_worktrees"] and resumed["status"]=="idle"
    assert hashlib.sha256(compact.read_bytes()).digest()==snapshot
    legacy,=state.rglob("*-v2.sqlite3")
    with sqlite3.connect(f"file:{legacy}?mode=ro",uri=True) as db:
        assert sorted(x for x, in db.execute("SELECT root FROM roots"))==sorted(map(os.fsencode,(repo,moved)))
    with (moved/"payload").open("r+b") as f:f.write(b"X")
    assert (repo/"payload").read_bytes()==payload
    assert git(moved,"status","--porcelain").strip()=="M payload"
    return dict(move_kept_keys=True, legacy_resumed_without_reindex=True, compact_preserved=True, independent_edit=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old",type=Path)
    parser.add_argument("new",type=Path)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        print(json.dumps(run_test(Path(tmp),args.old.resolve(strict=True),args.new.resolve(strict=True))))
