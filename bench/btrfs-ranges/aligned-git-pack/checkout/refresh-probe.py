#!/usr/bin/env python3
"""Attribute fresh clone reads to the individual native Git commands."""
import argparse
from functools import wraps
import json
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch

namespace = runpy.run_path(str(Path(__file__).with_name("run.py")))
cap = namespace["cap"]
trial = namespace["trial"]
trial.__globals__["TREES"] = 1
native = cap.git
measure = namespace["measure"]
parser = argparse.ArgumentParser(description=__doc__)
for name in ("writer", "scratch", "output"):
    parser.add_argument("--" + name, type=Path, required=True)
args = parser.parse_args()
records = []


@wraps(native)
def observed(env, path, *arguments, **kwargs):
    if Path(path).name == "worktree-0":
        metrics, value = measure(lambda: native(env, path, *arguments, **kwargs))
        records.append({"command": arguments[0], **metrics})
        return value
    return native(env, path, *arguments, **kwargs)


with tempfile.TemporaryDirectory(prefix="pack-refresh-probe-", dir=args.scratch) as folder:
    with patch.object(cap, "git", observed):
        row = trial(Path(folder), "aligned-clone", 1, args.writer.resolve(strict=True))
assert row["first_status_detected_same_size_restored_mtime"]
args.output.write_text(json.dumps(records, indent=2) + "\n")
