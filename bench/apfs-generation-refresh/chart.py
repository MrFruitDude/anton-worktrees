"""Regenerate the figure from the volume-bound holdout."""

from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
from summary import application, cli


def main():
    a = cli("volume-bound")["source"]
    rpc = application("volume-bound")
    warm = [
        ("Stock Git", a["git"]["both_ms"], "#6a7788"),
        ("Anton alpha.4", a["alpha4"]["both_ms"], "#8195aa"),
        ("Volume-bound proof", a["proof"]["both_ms"], "#087b67"),
    ]
    app = [
        ("Stock Git", rpc["stock"]["repeat_ms"], "#6a7788"),
        ("Anton alpha.4", rpc["alpha4"]["repeat_ms"], "#8195aa"),
        ("Volume-bound proof", rpc["proof"]["repeat_ms"], "#087b67"),
        ("T3 built-in cache", rpc["builtin"]["repeat_ms"], "#59468a"),
    ]
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 3.9), layout="constrained")
    ceiling = max(row[1] for row in warm + app) * 1.2
    for ax, title, rows in zip(
        axes,
        ("CLI checkout + first status", "Packaged T3 repeat checkout"),
        (warm, app),
    ):
        ax.set_axisbelow(True)
        ax.grid(axis="x", color="#e1e5e9", lw=0.7)
        for i, (name, ms, color) in enumerate(rows):
            ax.barh(i, ms, color=color, height=0.58)
            ax.text(ms + ceiling * 0.015, i, f"{ms:,.0f}", va="center", fontsize=10)
        ax.set(
            yticks=range(len(rows)),
            yticklabels=[r[0] for r in rows],
            ylim=(3.65, -0.65),
            xlim=(0, ceiling),
            xlabel="Median milliseconds",
        )
        ax.xaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.set_title(title, loc="left", fontweight="bold", fontsize=12)
        ax.tick_params(length=0)
        for edge in ax.spines.values():
            edge.set_visible(False)
    fig.suptitle(
        "6,001 public source files on Apple Silicon APFS",
        fontsize=15,
        fontweight="bold",
    )
    fig.savefig(Path(__file__).with_name("checkout.png"), dpi=175, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
