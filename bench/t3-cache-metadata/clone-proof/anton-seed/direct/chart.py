"""Plot the paired packaged T3 series with per-profile medians shown as points."""

import json
from pathlib import Path
from statistics import mean, median

import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
ARMS = [
    ("builtin", "Native T3", "#838998"),
    ("direct", "Anton, new helper per hit", "#5c88b7"),
    ("inline", "Anton, one verifier per profile", "#007865"),
]


def main():
    fig, axes = plt.subplots(2, 2, figsize=(11.5, 5.6), sharex=True)
    fig.subplots_adjust(
        left=0.24, right=0.95, bottom=0.11, top=0.80, hspace=0.62, wspace=0.25
    )
    fig.suptitle(
        "Keeping the verifier running reduced Anton checkout time",
        x=0.04,
        y=0.97,
        ha="left",
        fontsize=17,
        fontweight="bold",
    )
    fig.text(
        0.04,
        0.895,
        "Packaged T3 on 6,001 source files. Bars show six repeat hits per route. Dots show the two profile medians.",
        fontsize=10,
    )
    for col, (host, device) in enumerate(
        [("mini", "Mac mini"), ("macbook", "MacBook Pro")]
    ):
        report = json.loads((HERE / f"{host}-inline.json").read_text())
        assert report["status"] == "COMPLETE"
        for row, title in enumerate(("Checkout", "Checkout + first Git status")):
            ax = axes[row, col]
            for y, (arm, _, color) in enumerate(ARMS):
                pairs = []
                for profile in report["profiles"]:
                    if profile["arm"] == arm:
                        hits = [q for q in profile["requests"] if q["verified_hit"]]
                        assert len(hits) == 3
                        pairs.append(
                            [q["rpc_ms"] + (q["status_ms"] if row else 0) for q in hits]
                        )
                assert len(pairs) == 2
                estimate = median(pairs[0] + pairs[1])
                ax.barh(y, estimate, color=color, height=0.50)
                ax.scatter(
                    [median(p) for p in pairs],
                    [y - 0.09, y + 0.09],
                    s=15,
                    facecolor="white",
                    edgecolor="#242b33",
                    linewidth=0.8,
                    zorder=4,
                )
                ax.text(
                    max(estimate, *(median(p) for p in pairs)) + 25,
                    y,
                    f"{estimate:,.0f}",
                    va="center",
                    fontsize=10,
                )
            ax.set_title(
                f"{device}  ·  {title}", loc="left", fontsize=11, fontweight="bold"
            )
            ax.set_yticks(
                range(len(ARMS)), [a[1] for a in ARMS] if col == 0 else [""] * 3
            )
            ax.invert_yaxis()
            ax.set_xlim(0, 1630)
            ax.set_xticks([0, 500, 1000, 1500])
            ax.grid(axis="x", color="#e6e8eb")
            ax.set_axisbelow(True)
            ax.spines[:].set_visible(False)
            ax.tick_params(length=0, pad=4, labelsize=9)
            if row:
                ax.set_xlabel("milliseconds", fontsize=9)
    fig.savefig(HERE / "checkout.png", dpi=155, facecolor="white")
    plt.close(fig)


def disk_chart():
    fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.4), sharey=True)
    fig.subplots_adjust(left=0.075, right=0.985, top=0.72, bottom=0.15, wspace=0.10)
    fig.suptitle(
        "Four worktrees used less disk and read more data",
        x=0.04,
        y=0.97,
        ha="left",
        fontsize=16,
        fontweight="bold",
    )
    palette = [
        ("stock", "Stock Git", "#b7bdc5"),
        ("builtin", "Native T3", "#5c88b7"),
        ("inline", "Anton", "#007865"),
    ]
    for ax, host, title in zip(
        axes, ("mini", "macbook"), ("Mac mini", "MacBook Pro"), strict=True
    ):
        data = json.loads((HERE / f"{host}-allocation.json").read_text())
        assert data["status"] == "COMPLETE"
        for i, (arm, name, color) in enumerate(palette):
            rows = [p["device"] for p in data["profiles"] if p["arm"] == arm]
            assert len(rows) == 2
            values = [mean(r["growth_bytes"] for r in rows) / 2**20]
            for key in ("read_bytes", "write_bytes"):
                values.append(mean(r["device_io"][key] for r in rows) / 2**20)
            bars = ax.bar(
                [j + (i - 1) * 0.24 for j in range(3)],
                values,
                width=0.22,
                label=name,
                color=color,
            )
            ax.bar_label(
                bars,
                labels=[f"{v:.0f}" if v >= 1 else "<1" for v in values],
                padding=2,
                fontsize=8,
            )
        ax.set_title(title, loc="left", fontsize=12, fontweight="bold")
        ax.set_xticks(range(3), ["Retained", "Read", "Written"])
        ax.set_ylim(0, 760)
        ax.grid(axis="y", color="#e6e8eb")
        ax.set_axisbelow(True)
        ax.spines[:].set_visible(False)
        ax.tick_params(length=0, pad=4)
    axes[0].set_ylabel("MiB")
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="upper left",
        bbox_to_anchor=(0.035, 0.875),
        ncol=3,
        frameon=False,
    )
    fig.text(
        0.04,
        0.035,
        "Mean of two dedicated APFS volumes per route. Read and written include fixture setup, verification and shutdown.",
        fontsize=9,
    )
    fig.savefig(HERE / "disk.png", dpi=155, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
    disk_chart()
