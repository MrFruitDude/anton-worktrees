"""Plot whole-volume retained allocation from the measured Btrfs guest runs."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent


def measured(file, arms):
    rows = json.loads((HERE / file).read_text())["runs"]
    values = []
    for arm in arms:
        values.append(median(size(row) for row in rows if row["arm"] == arm) / 1e6)
    return values


def size(row):
    if "volume" in row:
        after, before = row["volume"]["after_sharing"], row["volume"]["empty"]
    elif "samples" in row:
        s = row["samples"]
        after, before = s["retained"]["disk_used_bytes"], s["empty"]["disk_used_bytes"]
    else:
        after, before = row["after"]["used"], row["empty"]["used"]
    return sum(after.values()) - sum(before.values())


def main():
    ordinary = ("ordinary", "worktree-share", "pack-share")
    compressed = ("stock", "shared", "aligned")
    data = [
        ("Two binary assets", "12 linked worktrees  ·  two runs per route",
         measured("results.json", ordinary)),
        ("Eight largest T3 TypeScript files", "12 linked worktrees  ·  zstd  ·  two runs per route",
         measured("fs-compression/results.json", compressed)),
        ("All 6,001 T3 source files", "12 linked worktrees  ·  one run per route",
         measured("public-corpus/results.json", ("ordinary", "worktree-share", "hybrid"))),
        ("All 6,001 T3 source files", "4 linked worktrees  ·  zstd  ·  one run per route",
         measured("fs-compression/full/results.json", compressed)),
    ]
    colors = ["#526274", "#497eaf", "#157764"]
    fig, axes = plt.subplots(2, 2, figsize=(11.2, 6.75))
    fig.subplots_adjust(left=0.055, right=0.967, top=0.73, bottom=0.14, hspace=.98, wspace=.18)
    fig.text(.055, .945, "What an aligned Git pack saves on disk", weight="bold", size=22, color="#172a3c")
    fig.text(.055, .895, "Whole Btrfs volume above empty, including Git objects, source, linked worktrees and filesystem metadata.",
             size=10.5, color="#46576a")
    fig.legend([Patch(color=c) for c in colors], ["Stock Git", "Shared worktrees", "Shared pack and worktrees"],
               ncol=3, loc="upper left", bbox_to_anchor=(.048, .866), frameon=False, fontsize=10)
    for axis, (name, detail, values) in zip(axes.flat, data):
        axis.text(0, 1.27, name, size=13, weight="bold", transform=axis.transAxes, color="#172a3c")
        axis.text(0, 1.075, detail, size=9, transform=axis.transAxes, color="#526274")
        axis.barh([2, 1, 0], values, color=colors, height=.55)
        axis.set(xlim=(0, max(values)*1.27), ylim=(-.6, 2.6)); axis.axis("off")
        for y, value in zip([2, 1, 0], values):
            axis.text(value + max(values)*.025, y, f"{value:,.2f} MB", va="center", size=9)
    fig.text(.055, .046, "Each panel has its own scale. The uncompressed full-source policy selected one font. The zstd policy selected 230 blobs.",
             size=9, color="#46576a")
    fig.savefig(HERE / "capacity.png", dpi=155, facecolor="white")


if __name__ == "__main__":
    main()
