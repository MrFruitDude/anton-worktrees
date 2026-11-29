"""Plot the median of each arm in two reversed Btrfs pairs."""

import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

ROOT = Path(__file__).resolve().parent
MIB = 1 << 20


def main():
    values = json.loads((ROOT / "stock-consumer-cold.json").read_text())
    assert values["status"] == "COMPLETE"
    runs = values["runs"]
    assert [row["arm"] for row in runs] == ["stock", "candidate", "candidate", "stock"]
    panels = (
        ("Retained storage", lambda row: sum(row["capacity_growth"].values())),
        ("Cold maintenance reads", lambda row: row["maintenance"]["vdb"]["read_bytes"]),
        (
            "Total writes through remount",
            lambda row: row["setup_through_remount"]["vdb"]["write_bytes"],
        ),
    )
    fig, axes = plt.subplots(1, len(panels), figsize=(10.5, 3.4))
    for ax, (title, measure) in zip(axes, panels):
        heights = [
            median(measure(row) / MIB for row in runs if row["arm"] == arm)
            for arm in ("stock", "candidate")
        ]
        bars = ax.bar(
            ["Stock Git", "Anton"], heights, color=["#5d7188", "#087e70"], width=0.6
        )
        ax.set_title(title, loc="left", fontsize=11, weight="bold", pad=9)
        ax.set_ylim(0, max(heights) * 1.18)
        ax.yaxis.set_major_locator(MaxNLocator(4))
        ax.bar_label(bars, fmt="%.1f", padding=3)
        ax.spines[["top", "left", "right"]].set_visible(False)
        ax.grid(axis="y", alpha=0.15)
        ax.set_axisbelow(True)
        ax.tick_params(length=0)
    axes[0].set_ylabel("MiB")
    fig.suptitle(
        "Twelve Git worktrees with identical Rust build outputs",
        x=0.06,
        ha="left",
        weight="bold",
    )
    fig.text(
        0.06,
        0.03,
        "Four build artifacts from one Rust dependency per tree. Each bar shows the median of two fresh Btrfs volumes.",
        fontsize=9,
    )
    fig.subplots_adjust(left=0.07, right=0.98, top=0.76, bottom=0.21, wspace=0.35)
    fig.savefig(ROOT / "storage-and-io.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    main()
