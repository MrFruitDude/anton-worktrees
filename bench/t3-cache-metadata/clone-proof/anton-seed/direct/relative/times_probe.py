"""Add timestamp observations outside the timed, disposable packaged T3 checkout."""

import hashlib
import os
import struct
import sys
from pathlib import Path


def summarize(roots, paths, begin, end):
    # Git and build tools consult mtime. All counts use integer wall-clock nanoseconds.
    assert end >= begin and len(paths) == 6001
    names = list(roots)
    rows = {name: {"fresh": 0, "older": 0, "later": 0} for name in names}
    digests = {name: hashlib.sha256() for name in names}
    equals = {name: 0 for name in names if name != "worktree"}
    for rel in paths:
        values = {
            name: (root / rel).lstat().st_mtime_ns for name, root in roots.items()
        }
        for name, ns in values.items():
            row = rows[name]
            key = "older" if ns < begin else "later" if ns > end else "fresh"
            row[key] += 1
            row["min_ns"] = min(row.get("min_ns", ns), ns)
            row["max_ns"] = max(row.get("max_ns", ns), ns)
            digests[name].update(os.fsencode(rel) + b"\0" + struct.pack(">Q", ns))
            if name != "worktree" and ns == values["worktree"]:
                equals[name] += 1
    for name, digest in digests.items():
        rows[name]["digest_sha256"] = digest.hexdigest()
    return {
        "files": len(paths),
        "request_start_ns": begin,
        "request_end_ns": end,
        "mtime": rows,
        "worktree_mtime_equal": equals,
    }


def instrument(workdir):
    path = workdir / "measured.py"
    source = path.read_text()
    old = [
        "            response = rpc(\n",
        "            wall_end = time.time_ns() // 1000\n            path = Path(response",
        "            mtime_samples = []\n",
    ]
    new = [
        "            wall_begin = time.time_ns()\n            response = rpc(\n",
        "            wall_end = time.time_ns() // 1000\n            wall_end_ns = time.time_ns()\n            path = Path(response",
        """            from times_probe import summarize
            observed_roots = {"source": repo, "worktree": path}
            if after:
                observed_roots["cache"] = after[0]
            observation = summarize(observed_roots, paths, wall_begin, wall_end_ns)
            observation.update(arm=arm, index=i, cache_ready_before=bool(before))
            with open(os.environ["ANTON_TIMES_RECORD"], "a") as record:
                print(json.dumps(observation), file=record, flush=True)
            mtime_samples = []
""",
    ]
    for search, replace in zip(old, new):
        assert source.count(search) == 1, search
        source = source.replace(search, replace)
    path.write_text(source)


if __name__ == "__main__":
    instrument(Path(sys.argv[1]))
