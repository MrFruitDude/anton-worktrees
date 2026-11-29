"""Sample CPU consumed by the Node server inside the measured cache transaction."""

import sys
from pathlib import Path
from patch import once


def transform(s):
    s = once(
        s,
        "const timings = { start: performance.now() };",
        "const initialCpu = process.cpuUsage(); const timings = { start: performance.now() };",
    )
    s = once(
        s,
        "timings.end = performance.now();",
        "timings.end = performance.now(); timings.cpu = process.cpuUsage(initialCpu);",
    )
    return s


if __name__ == "__main__":
    p = Path(sys.argv[1])
    p.write_text(transform(p.read_text()))
