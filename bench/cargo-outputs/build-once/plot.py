"""Plot measured wall times for two Cargo worktrees, including seed and clone costs."""
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

ROOT = Path(__file__).resolve().parent
COLORS = {"Stock Cargo": "#586777", "sccache": "#4e82aa", "Private dependency seed": "#197d68"}

def main():
    linux = json.loads((ROOT / "sccache/summary.json").read_text())
    mac = json.loads((ROOT / "mac/trial.json").read_text())["runs"]
    labels = {"stock": "Stock Cargo", "sccache": "sccache", "seed": "Private dependency seed"}
    figure, axes = plt.subplots(1, 2, figsize=(10, 3.7), sharey=True)
    for axis, title, order in zip(axes, ["Linux Btrfs", "macOS APFS"], [["stock", "sccache", "seed"], ["stock", "seed"]]):
        for i, arm in enumerate(order):
            if title.startswith("Linux"):
                times = [r["measured_total_ms"] for r in linux if r["policy"] == arm]
            else:
                times = []
                for r in mac:
                    if r["policy"] == arm:
                        phases = [r["a"], r["b"], *r["clone"].values()]
                        if r["prep"]:
                            phases.append(r["prep"])
                        times.append(sum(p["wall_ms"] for p in phases))
            color = COLORS[labels[arm]]
            axis.plot([i, i], [min(times), max(times)], color=color, linewidth=2)
            axis.scatter([i, i], times, color=color, s=38, zorder=3)
        axis.set_xticks(range(len(order)), [labels[a].replace("Private dependency seed", "Private\nseed") for a in order])
        axis.set_xlim(-0.5, len(order) - 0.5)
        axis.set_title(title, loc="left", fontsize=12, fontweight="bold")
        axis.yaxis.set_major_locator(MaxNLocator(nbins=5))
        axis.grid(axis="y", alpha=0.18)
        axis.spines[["top", "right"]].set_visible(False)
    axes[0].set_ylim(0, 1200)
    axes[0].set_ylabel("Time for two builds (ms)")
    figure.suptitle("Building two Git worktrees with one Rust dependency", x=0.08, ha="left",
                    fontsize=15, fontweight="bold")
    figure.text(0.08, 0.02, "Each dot is one trial. Seed times include preparation and both clones. "
                "sccache server startup is excluded.", fontsize=9)
    figure.tight_layout(rect=(0.02, 0.10, 1, 0.94))
    figure.savefig(ROOT / "two-builds.png", dpi=170, bbox_inches="tight")
    plt.close(figure)

if __name__ == "__main__":
    main()
