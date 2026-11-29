"""Measure RSS from an exec launched by a small native process."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from measure import BASE_SHA, archive_index, checksums, disjoint_archive, sha, warm


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("rss-helper", "archive", "holdout", "released", "cache8", "cache24", "scratch", "result"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--cpu", required=True, type=int)
    args = parser.parse_args()
    os.sched_setaffinity(0, {args.cpu})
    assert sha(args.archive) == BASE_SHA
    result = dict(units="KiB", note="Linux wait4 ru_maxrss from native child", cases={})
    with tempfile.TemporaryDirectory(prefix="check-rss-", dir=args.scratch) as temp:
        disjoint = Path(temp) / "distinct.anton"
        disjoint_archive(disjoint)
        for name, path in (("primary", args.archive), ("holdout", args.holdout), ("disjoint", disjoint)):
            expected = checksums(archive_index(path))
            cases = result["cases"][name] = []
            for order in (("released", "cache8", "cache24"), ("cache24", "cache8", "released")):
                warm(path)
                trial = dict(order=order, rss={})
                for arm in order:
                    run = subprocess.run([args.rss_helper, getattr(args, arm), "check", path],
                                         capture_output=True, text=True, check=True)
                    assert json.loads(run.stdout) == expected
                    trial["rss"][arm] = int(run.stderr)
                cases.append(trial)
    with args.result.open("x") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
