"""Plot the measured cost of sharing in each direction on compressed Btrfs."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent
ARMS = ("shared", "aligned", "clone-layout")
COLORS = ("#617183", "#c87838", "#207c72")


def rows(filename):
    report = json.loads((HERE / filename).read_text())
    assert report["status"] == "COMPLETE"
    return report["runs"]


def values(samples, metric):
    return [median(metric(r) for r in samples if r["arm"] == arm) for arm in ARMS]


def full_metric(row, key):
    end, start = (row["samples"][p] for p in ("retained", "empty"))
    if key == "allocation":
        return sum(end["disk_used_bytes"].values()) - sum(start["disk_used_bytes"].values())
    return sum(end[k] - start[k] for k in ("read_bytes", "written_bytes"))


def main():
    full = rows("full/direct.json") + rows("full/direct-reverse.json")
    validation = rows("object-reads.json")
    panels = [
        ("Retained disk", "Whole volume above empty, MB", values(full, lambda r: full_metric(r, "allocation") / 1e6)),
        ("Building and checking out", "Guest device reads + writes, MB", values(full, lambda r: full_metric(r, "io") / 1e6)),
        ("Open the worktree files", "Cold device read operations", values(validation, lambda r: median(
            s["cold_all"]["device_read_ops"] for s in r["worktree_reads"]))),
        ("Read the same blobs through Git", "Cold device read operations", values(validation, lambda r: median(
            s["cold"]["device_read_ops"] for s in r["object_reads"]))),
    ]
    fig, axes = plt.subplots(2, 2, figsize=(10.6, 7.2))
    fig.subplots_adjust(left=.06, right=.965, top=.72, bottom=.12, hspace=1.35, wspace=.15)
    fig.text(.06, .934, "Where shared Git data lives changes the I/O", weight="bold", size=22, color="#182d3d")
    fig.legend([Patch(color=c) for c in COLORS],
               ["Ordinary worktree sharing", "Pack supplies the worktree", "Worktree supplies the pack"],
               frameon=False, loc="upper left", bbox_to_anchor=(.05, .90), ncol=3, fontsize=10)
    fig.text(.06, .795, "ALL 6,001 T3 PATHS   /   FOUR LINKED WORKTREES", fontsize=9, color="#46596b", weight="bold")
    fig.text(.06, .40, "EIGHT LARGE TYPESCRIPT FILES   /   TWELVE LINKED WORKTREES", fontsize=9, color="#46596b", weight="bold")
    for i, (ax, (title, subtitle, sample)) in enumerate(zip(axes.flat, panels)):
        ax.text(0, 1.01, title, transform=ax.transAxes, weight="bold", size=14, va="bottom", color="#182d3d")
        ax.text(0, .86, subtitle, transform=ax.transAxes, size=9, color="#516474")
        ax.set(xlim=(0, 1.25 * max(sample)), ylim=(-.65, 3.6))
        ax.axis("off")
        for y, x, color in zip((2, 1, 0), sample, COLORS):
            ax.barh(y, x, color=color, height=.57)
            ax.text(x + max(sample)*.025, y, f"{x:.1f}" if i < 2 else f"{x:.0f}", va="center", fontsize=10)
    fig.text(.06, .042, "Two trial orders on fresh Btrfs volumes with zstd. Each panel starts at zero. Cold reads used verified page-cache eviction.",
             color="#516474", fontsize=9)
    fig.savefig(HERE / "direction.png", dpi=150, facecolor="white")


if __name__ == "__main__":
    main()
