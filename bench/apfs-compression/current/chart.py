"""Render the latest paired checkout and browser measurements."""

import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator


HERE = Path(__file__).resolve().parent
ARMS = ("builtin", "streamed", "direct")
LABELS = ("Built-in cache", "CPIO → ditto", "Direct tar")
COLORS = ("#607089", "#087e83", "#6553bd")
PAPER, INK, MUTED = "#f8fafc", "#182337", "#486077"


def samples(filename, value):
    rows = json.loads((HERE / filename).read_text())["runs"]
    pairs = [[value(row) for row in rows if row["arm"] == arm] for arm in ARMS]
    assert all(len(observations) == 2 for observations in pairs)
    return pairs


def retained(row):
    capacity = row["whole"]
    return (capacity["after_checkouts_and_caches"] - capacity["empty"]) / 1e6


def device_bytes(row, direction):
    snapshots = row["trace"]["snapshots"]
    counter = f"Bytes ({direction})"
    return (snapshots[-1]["device"][counter] - snapshots[0]["device"][counter]) / 1e6


def panel(axis, title, values, unit, precision, limit):
    axis.set_title(title, loc="left", color=INK, fontsize=12, fontweight="bold", pad=12)
    for index, (observations, color) in enumerate(zip(values, COLORS)):
        center = median(observations)
        axis.barh(index, center, height=0.58, color=color, zorder=2)
        axis.vlines(observations, index - 0.34, index + 0.34, color=INK, linewidth=1, zorder=3)
        axis.text(max(observations) + limit * 0.032, index, f"{center:.{precision}f}",
                  color=INK, va="center", fontsize=10, fontweight="bold")
    axis.set_xlim(0, limit)
    axis.set_ylim(2.65, -0.65)
    axis.set_yticks([])
    axis.xaxis.set_major_locator(MaxNLocator(nbins=5))
    axis.tick_params(axis="x", colors=MUTED, length=0, labelsize=9, pad=5)
    axis.set_xlabel(unit, color=MUTED, fontsize=9, loc="left", labelpad=7)
    axis.grid(axis="x", color="#dce4ec", linewidth=0.9)
    axis.set_axisbelow(True)
    axis.spines[:].set_visible(False)


def main():
    checkout, browser = "mac-checkout.json", "mac-ui.json"
    panels = (
        ("Retained APFS", samples(checkout, retained), "MB", 1, 180),
        ("Virtual-device reads", samples(checkout, lambda row: device_bytes(row, "Read")), "MB", 1, 180),
        ("Virtual-device writes", samples(checkout, lambda row: device_bytes(row, "Write")), "MB", 1, 180),
        ("Cache preparation CPU", samples(checkout, lambda row: row["trace"]["build"]["stage_cpu_s"]),
         "seconds", 2, 1.5),
        ("Warm checkout RPC", samples(checkout, lambda row: median(x["ms"] for x in row["records"][1:])),
         "milliseconds", 0, 280),
        ("Warm browser thread open",
         samples(browser, lambda row: median(x["ms"] for x in row["trace"]["browser"]["warm"])),
         "milliseconds", 1, 55),
    )
    fig, axes = plt.subplots(2, 3, figsize=(12, 6.4), facecolor=PAPER)
    fig.subplots_adjust(left=0.055, right=0.95, top=0.715, bottom=0.165, hspace=0.73, wspace=0.19)
    for axis, spec in zip(axes.flat, panels):
        axis.set_facecolor(PAPER)
        panel(axis, *spec)
    fig.text(0.055, 0.936, "Compressed T3 checkout caches reduce disk I/O",
             color=INK, fontsize=24, fontweight="bold")
    fig.text(0.055, 0.882, "T3 .5399 on Apple Silicon  •  1,615 TypeScript files  •  Four checkouts per profile",
             color=MUTED, fontsize=11)
    legend = [Patch(facecolor=color, label=label) for label, color in zip(LABELS, COLORS)]
    fig.legend(handles=legend, loc="upper left", bbox_to_anchor=(0.055, 0.846), ncols=3,
               frameon=False, fontsize=11, labelcolor=INK, borderaxespad=0, columnspacing=2.1)
    fig.text(0.055, 0.070, "Bars show medians. Ticks show the two observations for each arm.",
             color=MUTED, fontsize=9.5)
    fig.text(0.055, 0.041, "Warm timings use profile medians. Browser timings come from a separate paired run.",
             color=MUTED, fontsize=9.5)
    fig.savefig(HERE / "comparison.png", dpi=180, facecolor=PAPER)
    plt.close(fig)


if __name__ == "__main__":
    main()
