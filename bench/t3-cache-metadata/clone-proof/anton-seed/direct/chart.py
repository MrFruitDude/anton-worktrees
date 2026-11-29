"""Plot the paired packaged T3 series with per-profile medians shown as points."""

import json
from pathlib import Path
from statistics import median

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


if __name__ == "__main__":
    main()
