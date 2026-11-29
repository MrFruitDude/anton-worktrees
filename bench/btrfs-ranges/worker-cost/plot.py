"""Plot guest child CPU, including the Git children of the maintenance command."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent


def medians(data, layout=None):
    return [
        median(sum(phase["child_user_seconds"] + phase["child_system_seconds"]
                   for phase in row["phases"]) * 1000
               for row in data["runs"] if row["arm"] == arm
               and (layout is None or row["initial_layout"] == layout))
        for arm in ("git", "strata")
    ]


def main():
    source = json.loads((ROOT / "device/source-results.json").read_text())
    small = json.loads((ROOT / "device/results.json").read_text())
    layouts = sorted(set(row["initial_layout"] for row in small["runs"]))
    assert layouts == ["independent", "reflinked"]
    rows = [medians(source), *(medians(small, layout) for layout in layouts)]
    fig, ax = plt.subplots(figsize=(8.6, 3.85))
    fig.subplots_adjust(left=0.28, right=0.96, top=0.78, bottom=0.22)
    for shift, column, color, label in ((0.16, 0, "#777e88", "RC5"), (-0.16, 1, "#08726b", "Candidate")):
        heights = [2-index+shift for index in range(len(rows))]
        values = [row[column] for row in rows]
        bars = ax.barh(heights, values, height=0.25, color=color, label=label)
        ax.bar_label(bars, labels=[f"{value:.0f}" for value in values], padding=5, fontsize=10)
    ax.set_yticks([2, 1, 0], ["Public T3 source\n6,001 files", "Independent copies", "Reflinked copies"])
    ax.set_xlim(0, 750)
    ax.set_xlabel("Median child CPU per maintenance sweep (ms)")
    ax.grid(axis="x", color="#dfdfdf", linewidth=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(axis="y", length=0, pad=8)
    fig.text(0.035, 0.92, "CPU used by Linux worktree maintenance", fontsize=16, fontweight="bold")
    ax.legend(frameon=False, loc="upper right", ncol=2, bbox_to_anchor=(1.01, 1.22))
    fig.text(0.035, 0.035, "Isolated Btrfs guests. Four matched pairs for T3 source and two per copy layout.", fontsize=9, color="#424852")
    fig.savefig(ROOT / "worker-cpu.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    main()
