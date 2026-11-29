"""Render the median controlled concurrent CLI measurements."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from pathlib import Path
from summary import native


def main():
    fig, axes = plt.subplots(2, 2, figsize=(9, 5.6), layout="constrained")
    names = ["Stock Git", "Anton alpha.4", "Shared lock"]
    colors = ["#6a7788", "#8195aa", "#087b67"]
    for row, (host, label) in enumerate((("linux", "Btrfs"), ("mac", "APFS"))):
        data = native(f"{host}-large.json")
        for col, (key, unit) in enumerate(
            (
                ("new_payload_mib", "Additional file data (MiB)"),
                ("with_status_ms", "Create + first status (ms)"),
            )
        ):
            ax = axes[row, col]
            values = [data[k][key] for k in ("stock", "exclusive", "shared")]
            ax.barh(range(3), values, color=colors, height=0.58)
            ax.set(
                yticks=range(3),
                yticklabels=names,
                ylim=(2.55, -0.65),
                xlim=(0, max(values) * 1.25),
            )
            ax.set_title(
                f"{label}  |  {unit}", loc="left", fontsize=10, fontweight="bold"
            )
            for i, v in enumerate(values):
                ax.text(v + max(values) * 0.025, i, f"{v:.0f}", va="center")
            ax.grid(axis="x", lw=0.6, color="#dbe0e3")
            ax.set_axisbelow(True)
            ax.tick_params(length=0)
            for edge in ax.spines.values():
                edge.set_visible(False)
    fig.suptitle(
        "Four agents checking out the same 32 MiB tree", fontsize=15, fontweight="bold"
    )
    fig.savefig(
        Path(__file__).with_name("four-checkouts.png"), dpi=165, facecolor="white"
    )
    plt.close(fig)


if __name__ == "__main__":
    main()
