"""Plot paired Mac storage and I/O using the published raw samples."""
import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
COLORS = ["#556270", "#087e76"]


def metric(row, key):
    if key == "retained":
        volume = row["whole"]
        return (volume["after_checkouts_and_caches"] - volume["empty"]) / 1e6
    start, _, end = row["trace"]["snapshots"]
    counter = f"Bytes ({key})"
    return (end["device"][counter] - start["device"][counter]) / 1e6


def main():
    fig, axes = plt.subplots(1, 2, figsize=(9.5, 3.6), sharey=True)
    labels = ["Retained", "Device read", "Device written"]
    for ax, name, title in zip(axes, ["t3-stream.json", "t3-stream-all.json"],
                               ["256 largest files", "All 1,615 files"]):
        rows = json.loads((HERE / name).read_text())["runs"]
        for group, (key, label) in enumerate(zip(["retained", "Read", "Write"], labels)):
            for arm, (mode, color) in enumerate(zip(["builtin", "streamed"], COLORS)):
                values = [metric(r, key) for r in rows if r["arm"] == mode]
                assert len(values) == 2
                value = median(values)
                x = group + (arm - 0.5) * 0.38
                ax.bar(x, value, width=0.32, color=color)
                ax.text(x, value + 2, f"{value:.0f}", ha="center", fontsize=8)
        ax.set_title(title, loc="left", fontweight="bold")
        ax.set_xticks(range(3), labels)
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.grid(axis="y", color="#d8dddc", linewidth=0.6)
        ax.set_axisbelow(True)
    axes[0].set_ylabel("MB (decimal)")
    fig.suptitle("Four worktrees in the packaged T3 Mac app", x=0.06, ha="left", fontweight="bold")
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in COLORS]
    fig.legend(handles, ["Built-in cache", "Streamed compressed cache"], loc="lower center",
               ncols=2, frameon=False)
    fig.tight_layout(rect=(0, 0.10, 1, 0.98))
    fig.savefig(HERE / "t3-storage-io.png", dpi=170, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
