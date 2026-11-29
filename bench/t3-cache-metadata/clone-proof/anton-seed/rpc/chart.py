"""Render medians of matched repeat requests with Git's monitor enabled."""

import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator

root = Path(__file__).resolve().parent


def chart(series, candidate, label_candidate):
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.1), sharex=True, sharey=True)
    for ax, host, title in zip(
        axes, ["mini", "macbook"], ["Mac mini", "MacBook Pro"], strict=True
    ):
        profiles = json.loads((root / f"{host}-{series}.json").read_text())["profiles"]
        for arm, label, color, offset in [
            ("builtin", "T3 built-in", "#44648a", 0.16),
            (candidate, label_candidate, "#16836c", -0.16),
        ]:
            rows = [r for p in profiles if p["arm"] == arm for r in p["requests"][1:]]
            assert len(rows) == 6 and all(r["verified_hit"] for r in rows)
            values = [
                median(r["rpc_ms"] for r in rows),
                median(r["rpc_ms"] + r["status_ms"] for r in rows),
            ]
            bars = ax.barh(
                [1 + offset, offset], values, height=0.25, color=color, label=label
            )
            ax.bar_label(
                bars, labels=[f"{v:,.0f}" for v in values], padding=4, fontsize=9
            )
        ax.set(
            title=title,
            yticks=[1, 0],
            yticklabels=["Checkout", "Checkout +\nfirst status"],
            xlim=(0, 1610),
            ylim=(-0.45, 1.5),
            xlabel="Milliseconds",
        )
        ax.xaxis.set_major_locator(MultipleLocator(500))
        ax.tick_params(axis="both", length=0)
        ax.grid(axis="x", color="#d9dee3", lw=0.7)
        ax.set_axisbelow(True)
        for spine in ax.spines.values():
            spine.set_visible(False)
    fig.legend(
        *axes[0].get_legend_handles_labels(), loc="lower center", ncol=2, frameon=False
    )
    fig.subplots_adjust(left=0.12, right=0.98, bottom=0.32, top=0.87, wspace=0.15)
    fig.savefig(root / f"{series}-comparison.png", dpi=160, facecolor="white")
    plt.close(fig)


chart("monitor", "service", "Anton prototype")
chart("watcher", "watcher", "T3 with Rust watcher")
