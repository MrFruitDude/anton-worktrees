"""Plot median warm creation from the recorded end-to-end CLI runs."""
import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt


def main():
    folder = Path(__file__).parent
    fig, axes = plt.subplots(1, 2, figsize=(9.4, 4.2), sharey=True)
    for axis, title, filename in zip(axes, ("Linux · Btrfs", "macOS · APFS"), ("stream.json", "apfs.json")):
        measurements = json.loads((folder / filename).read_text())["runs"]
        for offset, (arm, label, color) in enumerate((
            ("stock", "Stock Git", "#8995a0"),
            ("baseline", "Anton alpha.3", "#355477"),
            ("candidate", "Bounded scan", "#187258"),
        )):
            values = [
                median(r["create"]["wall_ms"] for r in series["rows"] if r["arm"] == arm)
                for series in measurements
            ]
            bars = axis.bar([i + (offset - 1) * .26 for i in range(3)], values, width=.245, label=label, color=color)
            axis.bar_label(bars, fmt="%.1f", fontsize=7, padding=2)
        axis.set_title(title, loc="left", fontweight="bold")
        axis.set_xticks([0, 1, 2], ["0", "20,000", "100,000"])
        axis.set_xlabel("Packed tags")
        axis.spines[["top", "right"]].set_visible(False)
        axis.set_axisbelow(True)
        axis.grid(axis="y", alpha=.16)
    axes[0].set_ylabel("Median checkout creation (ms)")
    axes[0].set_ylim(0, 55)
    fig.suptitle("Checkout time as the packed tag list grows", x=.08, ha="left", fontweight="bold")
    fig.legend(*axes[0].get_legend_handles_labels(), ncols=3, loc="lower center", frameon=False)
    fig.tight_layout(rect=(0, .08, 1, .95))
    fig.savefig(folder / "checkout.png", dpi=160, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
