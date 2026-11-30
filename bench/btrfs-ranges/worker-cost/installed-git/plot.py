"""Render the published-package comparison from the recorded Btrfs trials."""

import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt


HERE = Path(__file__).resolve().parent


def measurements(trial):
    start = trial["volumes"]["empty"]
    end = trial["volumes"]["linked_worktrees"]
    retained = sum(end["used"].values()) - sum(start["used"].values())
    timings = trial["checkouts"]
    return (
        retained / 1e6,
        median(row["create_ns"] for row in timings) / 1e9,
        median(row["through_status_ns"] for row in timings) / 1e9,
    )


def main():
    product = json.loads((HERE / "results.json").read_text())
    controls = HERE / "../../aligned-git-pack/fs-compression/snapshots/results.json"
    stock = [row for row in json.loads(controls.read_text())["runs"] if row["arm"] == "stock"]
    assert product["status"] == "COMPLETE" and product["dispatch_fix_verified"]
    groups = (stock, product["rc6_reused_controls"], product["runs"])
    assert [len(group) for group in groups] == [1, 2, 1]
    values = [
        [median(metric) for metric in zip(*(measurements(trial) for trial in group))]
        for group in groups
    ]
    labels = ["Stock Git", "RC6 · 0/12 hits", "RC7 · 12/12 hits"]
    colors = ["#82919c", "#536980", "#087b6d"]

    fig, axes = plt.subplots(1, 3, figsize=(12.5, 4.5))
    fig.subplots_adjust(left=0.16, right=0.96, top=0.68, bottom=0.24, wspace=0.35)
    fig.text(0.04, 0.90, "Warming from a separate download", fontsize=21, weight="bold")
    fig.text(0.04, 0.82, "12 linked worktrees of T3’s 6,001-path source tree on Btrfs",
             fontsize=12, color="#3e5161")
    for column, (ax, title) in enumerate(zip(axes, ("Retained space", "Checkout", "Checkout + first status"))):
        heights = [row[column] for row in values]
        ax.barh(range(3), heights, color=colors, height=0.54)
        ax.set_title(title, loc="left", fontsize=13, weight="bold", pad=10)
        ax.set_yticks(range(3), labels if column == 0 else [""] * 3)
        ax.invert_yaxis()
        scale = max(heights)
        ax.set_xlim(0, scale * 1.42)
        for y, length in enumerate(heights):
            label = f"{length:.0f} MB" if column == 0 else f"{length:.2f} s"
            ax.text(length + scale * 0.045, y, label, va="center", fontsize=10)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.tick_params(axis="both", length=0, pad=8)
        ax.set_xticks([])
    fig.text(0.04, 0.10, "Space includes Git, tools, seeds and filesystem metadata. Timings are medians per checkout.",
             fontsize=10, color="#3e5161")
    fig.text(0.04, 0.05, "One stock guest, two RC6 fallback guests and one RC7 guest. Lower is better in all three panels.",
             fontsize=10, color="#3e5161")
    fig.savefig(HERE / "comparison.png", dpi=155)
    plt.close(fig)


if __name__ == "__main__":
    main()
