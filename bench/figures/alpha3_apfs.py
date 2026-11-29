#!/usr/bin/env python3
"""Render the matched APFS capacity trials and separate T3 cache readiness trials."""

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
CAPACITY = BENCH / "results/apfs-source-rc4/strict-provenance"
SEAM = BENCH / "apfs-native-source-sharing"

INK = "#172337"
MUTED = "#46586d"
GRAY = "#566a83"
TEAL = "#007c70"
GRID = "#dce4e9"


def read_complete(path):
    result = json.loads(path.read_text())
    assert result["status"] == "COMPLETE", path
    assert all(row["status"] == "COMPLETE" for row in result["arms"]), path
    return result


def capacity_gb(arm):
    result = read_complete(CAPACITY / f"{arm}.json")
    assert result["versions"]["t3"].endswith(".5399")
    row, = result["arms"]
    assert len(row["requests"]) == 40 and row["scratch_cleaned"]
    return row["total_above_empty_bytes"] / 1e9


def readiness_seconds(order):
    result = read_complete(SEAM / f"homebrew-{order}.json")
    assert result["t3_version"].endswith(".5413")
    arms = {row["arm"]: row["ready_after_cold_rpc_ms"] / 1000 for row in result["arms"]}
    return arms["control"], arms["candidate"]


def style_axis(axis, subtitle, unit, limit, step):
    axis.text(0, 1.045, subtitle, transform=axis.transAxes, fontsize=11, color=MUTED)
    axis.set(xlim=(0, limit), xlabel=unit)
    axis.xaxis.set_major_locator(MultipleLocator(step))
    axis.set_axisbelow(True)
    axis.grid(axis="x", color=GRID, linewidth=0.8)
    axis.spines[:].set_visible(False)
    axis.tick_params(axis="both", length=0, colors=MUTED, pad=8)
    axis.xaxis.label.set_color(MUTED)
    axis.invert_yaxis()


def plot():
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 11, "text.color": INK})
    figure, (storage, readiness) = plt.subplots(1, 2, figsize=(13, 5))
    figure.subplots_adjust(left=0.15, right=0.965, top=0.71, bottom=0.23, wspace=0.51)
    figure.text(0.045, 0.925, "APFS source sharing", fontsize=24, weight="bold")
    figure.text(0.045, 0.853, "Storage and cache readiness measured in separate T3 trials",
                color=MUTED, fontsize=12)

    values = [capacity_gb(arm) for arm in ("stock", "builtin", "exact", "candidate")]
    paths = ["Stock T3", "T3 built-in cache", "Anton exact seed", "Anton source sharing"]
    bars = storage.barh(paths, values, height=0.57, color=[GRAY] * 3 + [TEAL])
    storage.bar_label(bars, fmt="%.3f", padding=6, color=INK, fontsize=11)
    storage.set_title("Disk use after 40 worktrees", loc="left", pad=32, weight="bold")
    style_axis(storage, "T3 nightly .5399 · APFS container use above empty",
               "Decimal GB", 6.05, 1)

    for y, order in enumerate(("forward", "reverse")):
        control, candidate = readiness_seconds(order)
        readiness.plot([control, candidate], [y, y], color="#a7b6c3", linewidth=2, zorder=2)
        for value, color in [(control, GRAY), (candidate, TEAL)]:
            readiness.scatter(value, y, s=65, color=color, zorder=3)
            readiness.annotate(f"{value:.2f}", (value, y), xytext=(0, 11),
                               textcoords="offset points", ha="center", color=INK)
    readiness.set_yticks([0, 1], ["Control first", "Sharing first"])
    readiness.set_ylim(-0.62, 1.62)
    readiness.set_title("Cache readiness after first checkout", loc="left", pad=32, weight="bold")
    style_axis(readiness, "T3 nightly .5413 · Two matched staging trials",
               "Seconds after first create RPC returned", 8.55, 2)
    for x, text, color in [(0, "●  T3 native cache", GRAY), (0.47, "●  With source sharing", TEAL)]:
        readiness.text(x, -0.41, text, transform=readiness.transAxes, color=color, fontsize=10)

    figure.text(0.045, 0.058, "One Apple Silicon MacBook Pro · macOS 27.2.1 · 6,001 tracked files",
                color=MUTED, fontsize=9.5)
    figure.savefig(HERE / "alpha3-apfs.png", dpi=180, facecolor="white")
    plt.close(figure)


if __name__ == "__main__":
    plot()
