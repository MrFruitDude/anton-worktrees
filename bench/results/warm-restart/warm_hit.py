"""Time owner-private, previously prepared HEAD warm calls."""
import argparse
import json
from pathlib import Path
import resource
from statistics import median
import tempfile
import time

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))
from warm_restart import Fixture


def cpu():
    use = resource.getrusage(resource.RUSAGE_CHILDREN)
    return use.ru_utime + use.ru_stime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("control", "candidate", "scratch", "git"):
        parser.add_argument("--" + name, type=lambda p: Path(p).resolve(strict=True), required=True)
    args = parser.parse_args()
    rows = []
    with tempfile.TemporaryDirectory(dir=args.scratch) as temp:
        base = Path(temp)
        fixtures = {}
        for arm, binary in (("control", args.control), ("candidate", args.candidate)):
            root = base / arm
            root.mkdir()
            fixture = Fixture(root, binary, args.git)
            fixtures[arm] = fixture
            assert fixture.warm().stdout == b'{"warm":true}\n'
        try:
            for pair in range(12):
                order = tuple(fixtures)
                if pair % 2:
                    order = order[::-1]
                for arm in order:
                    start, begun = cpu(), time.perf_counter_ns()
                    result = fixtures[arm].warm()
                    duration = (time.perf_counter_ns() - begun) / 1e6
                    used = (cpu() - start) * 1000
                    assert result.stdout == b'{"warm":true}\n' and not result.stderr
                    rows.append(dict(pair=pair, arm=arm, wall_ms=duration, cpu_ms=used))
        finally:
            for fixture in fixtures.values():
                fixture.clear()
    print(json.dumps(dict(rows=rows, median={
        arm: {name: median(row[name] for row in rows if row["arm"] == arm)
              for name in ("wall_ms", "cpu_ms")} for arm in fixtures}), indent=2))


if __name__ == "__main__":
    main()
