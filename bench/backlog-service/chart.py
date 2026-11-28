"""Render the measured Linux maintenance and packaged T3 comparisons."""
import json
import math
from pathlib import Path
from statistics import median
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = Path(__file__).parent
maintenance = json.loads((root/"results.json").read_text())["trials"]
browser = json.loads((root/"browser.json").read_text())["trials"]
assert len(maintenance) == 8 and len(browser) == 9
fig, axes = plt.subplots(1, 2, figsize=(9.4, 4.4))
colors = ["#aab4bd", "#346789", "#23806a"]
for i, mode in enumerate(("single", "backlog")):
    rows = [r["elapsed_s"] for r in maintenance if r["mode"] == mode]
    axes[0].bar(i, median(rows), color=colors[i+1], width=.58)
    axes[0].scatter([i]*len(rows), rows, s=26, facecolor="white", edgecolor="#263c4d", zorder=5)
axes[0].set(xticks=[0,1], xticklabels=["Single pass", "Backlog"], ylabel="Seconds",
            title="Time to finish maintenance")
for i, mode in enumerate(("stock", "single", "backlog")):
    clicks = sorted(c["ms"] for row in browser if row["mode"] == mode for c in row["clicks"])
    med = median(clicks)
    tail = clicks[math.ceil(.95 * len(clicks)) - 1]
    axes[1].bar(i, med, color=colors[i], width=.58)
    axes[1].plot([i,i], [med,tail], color="#253b4a", lw=1.3)
    axes[1].scatter(i, tail, marker="_", s=100, color="#253b4a")
axes[1].set(xticks=[0,1,2], xticklabels=["Stock T3", "Single pass", "Backlog"],
            title="Warm T3 thread opens", ylabel="Milliseconds")
for ax in axes:
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e5eaef")
    ax.spines[["top","right"]].set_visible(False)
fig.subplots_adjust(left=.08, right=.98, top=.85, bottom=.24, wspace=.32)
fig.text(.08,.115,"Bars show medians. Dots show all four trials.",size=9)
fig.text(.08,.065,"Test timer interval was 250 ms.",size=9)
fig.text(.58,.115,"Lines reach p95 across 72 clicks per arm.",size=9)
fig.text(.58,.065,"One activation per managed profile.",size=9)
fig.savefig(root/"comparison.png", dpi=155, bbox_inches="tight")
