"""Measure the index-only conversion and balanced warm startup/read comparisons."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import resource
import statistics
import subprocess
import tempfile
import time


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def timed(command):
    begin = resource.getrusage(resource.RUSAGE_CHILDREN)
    now = time.monotonic()
    raw = subprocess.check_output(command, text=True, timeout=180)
    wall = time.monotonic() - now
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = end.ru_utime - begin.ru_utime + end.ru_stime - begin.ru_stime
    return {"wall_s": wall, "cpu_s": cpu, "detail": json.loads(raw)}


def percentiles(values, divisor):
    return {"p50": statistics.median(values) / divisor,
            "p95": sorted(values)[math.ceil(.95 * len(values)) - 1] / divisor}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("binary", "v3", "v4", "scratch", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="repeat-", dir=args.scratch) as folder:
        copy = Path(folder) / "another.v4"
        conversion = timed([args.binary, "compact-index", args.v3, copy])
        assert digest(copy) == digest(args.v4)
    batches = [timed([args.binary, "compare-indexes", args.v3, args.v4, "48"]) for _ in range(3)]
    stats = {}
    for index, version in enumerate(("v3", "v4")):
        stats[version] = {}
        for key, metric, divisor, count in (("startup_ns", "startup_ms", 10**6, 48),
                                            ("warm_read_ns", "warm_read_us", 10**3, 1024)):
            values = [sample for batch in batches for sample in batch["detail"][key][index]]
            assert len(values) == 3 * count
            stats[version][metric] = percentiles(values, divisor)
    args.output.write_text(json.dumps({"state": "complete", "conversion": conversion,
                         "summary": stats, "repeated": batches}, indent=2) + "\n")
