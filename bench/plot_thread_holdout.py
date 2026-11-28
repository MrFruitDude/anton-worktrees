"""Render the four-pair packaged T3 holdout from the measured JSON samples."""
from collections import Counter
import json
from math import ceil
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import StrMethodFormatter

BENCH = Path(__file__).resolve().parent
HOSTS = {"apfs": "macOS\nAPFS", "btrfs": "Linux\nBtrfs"}
ARMS = {
    "stock": ("Stock Git", "#506174", "o"),
    "candidate": ("Anton candidate", "#00766C", "D"),
}
INK = "#162635"
MUTED = "#4F5F6D"
RULE = "#D9E1E8"


def summarize(values):
    ordered = sorted(values)
    return median(ordered), ordered[ceil(len(ordered) * 0.95) - 1]


def measured():
    """Compute pooled summaries with the same samples and p95 rule as the report."""
    stats = {}
    for filesystem in HOSTS:
        raw = json.loads((BENCH / "results" / f"thread-open-holdout-{filesystem}.json").read_text())
        trials = raw["trials"]
        expected = Counter((pair, arm) for pair in range(1, 5) for arm in ARMS)
        if raw["status"] != "PASS" or Counter((row["pair"], row["arm"]) for row in trials) != expected:
            raise ValueError(f"{filesystem}: expected four completed pairs")
        for arm in ARMS:
            arm_trials = [row for row in trials if row["arm"] == arm]
            creates = [sample["ms"] for trial in arm_trials for sample in trial["creates"]]
            opens = [sample["ms"] for trial in arm_trials for sample in trial["warm"]]
            if (len(creates), len(opens)) != (16, 160):
                raise ValueError(f"{filesystem} {arm}: expected 16 creates and 160 warm opens")
            stats[filesystem, arm] = summarize(creates), summarize(opens)
    return stats


def verify_report(stats):
    path = BENCH / "results" / "thread-open-holdout.md"
    matched = set()
    for line in path.read_text().splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        key = cells[0].lower(), cells[1]
        if key not in stats:
            continue
        actual = tuple(f"{p50:.1f} / {p95:.1f}" for p50, p95 in stats[key])
        if actual != (cells[2], cells[4]):
            raise ValueError(f"{key}: plot data disagrees with {path.name}")
        matched.add(key)
    if matched != stats.keys():
        raise ValueError(f"{path.name}: missing latency rows")


def mark(axis, x, y, color, marker, label):
    axis.plot(x, y, marker=marker, color=color, markersize=6.5, zorder=3)
    axis.annotate(
        label, (x, y), (9, 0), textcoords="offset points", va="center",
        fontsize=9.5, color=color, fontweight="bold",
    )


def render():
    stats = measured()
    verify_report(stats)
    fig, (create, tail, warm) = plt.subplots(1, 3, figsize=(10.0, 3.75))
    fig.subplots_adjust(left=0.135, right=0.97, bottom=0.165, top=0.68, wspace=0.28)
    fig.text(0.045, 0.91, "Packaged T3 worktree and thread latency",
             color=INK, fontsize=18, fontweight="bold")
    fig.text(0.045, 0.835, "Four paired trials per host · Milliseconds", color=MUTED, fontsize=10)
    handles = [
        Line2D([], [], color=color, marker=marker, linestyle="none", markersize=7, label=label)
        for label, color, marker in ARMS.values()
    ]
    fig.legend(handles=handles, loc="center right", bbox_to_anchor=(0.975, 0.856),
               ncol=2, frameon=False, fontsize=10, labelcolor=INK, columnspacing=1.1)

    for axis, title, limit, ticks in (
        (create, "Create RPC · Median", 600, [0, 200, 400, 600]),
        (tail, "Create RPC · p95", 7600, [0, 2000, 4000, 6000]),
        (warm, "Warm thread open", 235, [0, 50, 100, 150, 200]),
    ):
        axis.set_title(title, loc="left", pad=11, fontsize=11, fontweight="bold", color=INK)
        axis.set(xlim=(0, limit), ylim=(0.2, 3.65), xticks=ticks, yticks=[])
        axis.xaxis.set_major_formatter(StrMethodFormatter("{x:,.0f}"))
        axis.tick_params(axis="x", length=0, labelsize=8.5, colors=MUTED, pad=5)
        axis.grid(axis="x", color=RULE, lw=0.7)
        axis.set_axisbelow(True)
        axis.axhline(1.925, color=RULE, lw=0.75)
        for spine in axis.spines.values():
            spine.set_visible(False)

    create.set_yticks([2.9, 0.95], HOSTS.values(), color=INK, fontsize=10, fontweight="bold")
    create.tick_params(axis="y", length=0, pad=13)
    for filesystem, center in zip(HOSTS, (2.9, 0.95)):
        for arm, offset in zip(ARMS, (0.35, -0.35)):
            _, color, marker = ARMS[arm]
            y = center + offset
            (create_p50, create_p95), (warm_p50, warm_p95) = stats[filesystem, arm]
            mark(create, create_p50, y, color, marker, f"{create_p50:,.1f}")
            mark(tail, create_p95, y, color, marker, f"{create_p95:,.1f}")
            warm.hlines(y, warm_p50, warm_p95, color=color, lw=1.65)
            warm.vlines(warm_p95, y - 0.13, y + 0.13, color=color, lw=1.55)
            warm.plot(warm_p50, y, marker=marker, color=color, markersize=5.5, zorder=3)
            warm.annotate(
                f"{warm_p50:.1f} / {warm_p95:.1f}", (warm_p95, y), (7, 0),
                textcoords="offset points", va="center", fontsize=9, color=color,
                fontweight="bold",
            )

    fig.text(0.045, 0.065,
             "Create p95 is the maximum of 16 RPCs per arm. Both Linux arms used native Git.",
             color=MUTED, fontsize=8.9)
    fig.text(0.045, 0.025,
             "Warm opens show median / p95 across 160 opens per arm.",
             color=MUTED, fontsize=8.9)
    path = BENCH / "figures" / "t3-holdout.png"
    fig.savefig(path, dpi=180, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    render()
