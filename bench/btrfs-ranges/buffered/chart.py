"""Draw the isolated-device comparison from all eight guest trials."""
import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
runs = json.loads((root / "device.json").read_text())["runs"]
assert len(runs) == 8 and all(run["verified"] for run in runs)
metrics = [
    ("Read operations", lambda r: r["io"]["read_ops"], ",.0f"),
    ("Write operations", lambda r: r["io"]["write_ops"], ",.0f"),
    ("Data written (MiB)", lambda r: r["io"]["write_bytes"] / 2**20, ".2f"),
    ("Data read (MiB)", lambda r: r["io"]["read_bytes"] / 2**20, ".2f"),
    ("Guest CPU (seconds)", lambda r: r["guest_cpu"], ".3f"),
    ("Elapsed time (seconds)", lambda r: r["wall"], ".3f"),
]
fig, axes = plt.subplots(2, 3, figsize=(10.6, 5.6))
for axis, (title, value, fmt) in zip(axes.flat, metrics):
    values = [median(value(r) for r in runs if r["arm"] == arm) for arm in ("previous", "buffered")]
    bars = axis.barh([1, 0], values, height=.55, color=["#9aa6b2", "#007b70"])
    axis.set_xlim(0, max(values) * 1.42)
    axis.set_title(title, fontsize=12, loc="left", weight="bold")
    axis.bar_label(bars, labels=[format(v, fmt) for v in values], padding=4, fontsize=10)
    axis.set_yticks([1, 0], ["Previous", "Buffered"])
    axis.set_xticks([])
    axis.tick_params(length=0)
    axis.spines[:].set_visible(False)
fig.suptitle("Btrfs background maintenance on changed files", x=.065, ha="left", fontsize=19)
fig.subplots_adjust(left=.09, right=.99, top=.81, bottom=.15, hspace=.75, wspace=.46)
fig.text(.065, .055, "Medians across four matched pairs on fresh virtual disks. Both workers shared the same 10.5 MiB.", fontsize=10)
fig.savefig(root / "device.png", dpi=155, bbox_inches="tight")
