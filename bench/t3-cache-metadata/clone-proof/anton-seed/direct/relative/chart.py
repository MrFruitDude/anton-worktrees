"""Plot checkout medians from the matched command-line and packaged T3 trials."""

import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
COLORS = ("#475569", "#21687a", "#be551d")
HOSTS = ("mini", "macbook")


def data(host, packaged):
    if packaged:
        profiles = json.loads((HERE / f"{host}-rpc.json").read_text())["profiles"]
        return [
            median(
                request["rpc_ms"]
                for profile in profiles
                if profile["arm"] == arm
                for request in profile["requests"]
                if request["verified_hit"]
            )
            for arm in ("builtin", "rebuilt", "parallel")
        ]
    rows = json.loads((HERE / f"{host}.json").read_text())["rows"]
    return [
        median(row["create"]["wall_ms"] for row in rows if row["arm"] == arm)
        for arm in ("git", "absolute", "relative")
    ]


def main():
    fig, axes = plt.subplots(2, 2, figsize=(10, 4.6), sharex=True)
    fig.subplots_adjust(
        left=0.20, right=0.96, top=0.76, bottom=0.17, hspace=0.45, wspace=0.65
    )
    for i, (host, label) in enumerate(zip(HOSTS, ("Mac mini", "MacBook Pro"))):
        for j, (packaged, heading) in enumerate(
            ((False, "Standalone"), (True, "Packaged T3"))
        ):
            ax = axes[i][j]
            names = (
                "Native T3 cache" if packaged else "Native Git",
                "Anton, full path",
                "Anton, parent directory",
            )
            values = data(host, packaged)
            ax.barh([0, 1, 2], values, height=0.68, color=COLORS)
            for y, value in enumerate(values):
                ax.text(value + 8, y, f"{value:.0f}", va="center", fontsize=10)
            ax.set_yticks([0, 1, 2], names, fontsize=9)
            ax.set_ylim(2.65, -0.65)
            ax.set_xlim(0, 750)
            ax.set_xticks([0, 200, 400, 600])
            ax.set_title(
                f"{label}  |  {heading}", loc="left", weight="bold", pad=7, fontsize=11
            )
            ax.set_axisbelow(True)
            ax.grid(axis="x", lw=0.5, color="#d7dee5")
            ax.tick_params(length=0)
            for spine in ax.spines.values():
                spine.set_visible(False)
    fig.text(0.065, 0.925, "Time to create a warm worktree", fontsize=18, weight="bold")
    fig.text(
        0.065,
        0.86,
        "Median milliseconds across six repeat checkouts per arm and host",
        fontsize=10,
        color="#425563",
    )
    fig.text(
        0.065,
        0.045,
        "Public T3 source, 6,001 files. Packaged trials use T3 nightly .5413 and include its Git index refresh.",
        fontsize=9,
        color="#425563",
    )
    fig.savefig(HERE / "checkout.png", dpi=160, facecolor="white")


if __name__ == "__main__":
    main()
