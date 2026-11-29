"""Plot the complete cold rescan window, including its final remount."""
import json
from pathlib import Path
from statistics import mean

import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent
result = json.loads((HERE / "results.json").read_text())
assert result["status"] == "COMPLETE" and len(result["runs"]) == 4
rows = {
    arm: [r["second"]["through_remount"] for r in result["runs"] if r["arm"] == arm]
    for arm in ("baseline", "skip")
}
assert all(len(pair) == 2 for pair in rows.values())
metrics = [
    ("Device reads", "MiB", lambda row: row["vdb"]["read_bytes"] / 2**20),
    ("Process CPU", "ms", lambda row: row["process_cpu_ms"]),
    ("Device writes", "MiB", lambda row: row["vdb"]["write_bytes"] / 2**20),
]
colors = ("#627681", "#007771")
fig, axes = plt.subplots(1, 3, figsize=(10.8, 3.9))
fig.subplots_adjust(left=.065, right=.98, bottom=.25, top=.70, wspace=.35)
fig.text(.065, .90, "Rescanning an already-shared Bun dependency", fontsize=20, weight="bold")
fig.text(.065, .805, "Two independent files, 63.06 MiB each, on compressed Linux Btrfs.",
         fontsize=11, color="#424a51")
for ax, (title, unit, read) in zip(axes, metrics):
    values = [[read(row) for row in arm_rows] for arm_rows in rows.values()]
    for x, (samples, color) in enumerate(zip(values, colors)):
        average = mean(samples)
        ax.bar(x, average, width=.62, color=color)
        ax.text(x, average, f"{average:.2f}" if unit == "MiB" else f"{average:.1f}",
                ha="center", va="bottom", fontsize=11)
    ax.set_title(f"{title} ({unit})", loc="left", fontsize=12, weight="bold")
    ax.set_ylim(0, max(max(pair) for pair in values) * 1.23)
    ax.set_xticks([])
    ax.tick_params(axis="y", length=0)
    ax.spines[:].set_visible(False)
    ax.grid(axis="y", alpha=.14)
    ax.set_axisbelow(True)
fig.legend([Patch(color=color) for color in colors], ["Previous range worker", "Verified rescan"],
           loc="lower left", bbox_to_anchor=(.055, .075), ncol=2, frameon=False)
fig.text(.065, .045, "Mean of two trials per build on fresh virtual disks. Filesystem caches were cold. Includes final remount.",
         fontsize=9, color="#424a51")
fig.savefig(HERE / "comparison.png", dpi=160, facecolor="white")
