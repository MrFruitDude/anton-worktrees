"""Warm native baseline for the exact mounted-read schedule."""
import argparse
import json
from pathlib import Path
from benchmark import choose, load_archive, workload

parser = argparse.ArgumentParser(description=__doc__)
for arg in ("archive", "inventory", "output"):
    parser.add_argument("--" + arg, type=Path, required=True)
a = parser.parse_args()
repeat, disjoint, meta = choose(load_archive(a.archive), json.loads(a.inventory.read_text()))
data = {"fixture": meta}
for name, rows in (("reuse", repeat), ("disjoint", disjoint)):
    workload(rows, None)  # Prime each native path before the measurements.
    data[name] = [workload(rows, None) for _ in range(3)]
a.output.write_text(json.dumps(data, indent=2) + "\n")
