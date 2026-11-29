"""Plot private payload, CPU and virtual-device traffic for the measured staging command."""
import json
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
raw = json.loads((here / "io.json").read_text())
assert raw["status"] == "COMPLETE"
arms = ["stock", "full", "large"]
groups = [[row for row in raw["rows"] if row["arm"] == arm] for arm in arms]
assert all(len(group) == 2 for group in groups)
labels = ["Native Git", "Full sharing", "64 KiB minimum"]
colors = ["#61788f", "#4970a6", "#167268"]
metrics = [
    ("Private cache payload", "MB", lambda r: r["private_payload_bytes"] / 1e6),
    ("CPU during staging", "seconds", lambda r: r["child_cpu_s"]),
    ("Virtual-device traffic", "MB read + written",
     lambda r: (r["device_io"]["write_bytes"] + r["device_io"]["read_bytes"]) / 1e6),
]
fig, axes = plt.subplots(1, 3, figsize=(11.4, 3.6), sharey=True)
for ax, (title, unit, value) in zip(axes, metrics):
    values = [mean(value(row) for row in group) for group in groups]
    bars = ax.barh(range(3), values, color=colors, height=0.55)
    ax.bar_label(bars, labels=[f"{x:.2f}" if unit == "seconds" else f"{x:.1f}"
                               for x in values], padding=4)
    ax.set_title(title, loc="left", fontsize=12, weight="bold", pad=12)
    ax.set_xlabel(unit)
    ax.set_xlim(0, max(values) * 1.28)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#dce4e9")
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0)
axes[0].set_yticks(range(3), labels)
axes[0].invert_yaxis()
fig.suptitle("Preparing T3’s Git cache on APFS", x=0.02, ha="left", weight="bold", fontsize=19)
fig.subplots_adjust(left=0.14, right=0.98, top=0.74, bottom=0.26, wspace=0.23)
fig.text(0.02, 0.04, "6,001 public source files · Two trials per route · Warm Git objects · Decimal MB",
         color="#46586d", fontsize=10)
fig.savefig(here / "staging.png", dpi=150, facecolor="white")
