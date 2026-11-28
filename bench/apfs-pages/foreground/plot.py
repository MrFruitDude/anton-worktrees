"""Plot both paired packaged T3 trials. Run from any directory."""
import json
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt

folder = Path(__file__).resolve().parent
samples = []
for filename in ("matched-initial.json", "matched-reversed.json"):
    trials = json.loads((folder / filename).read_text())["trials"]
    samples.append({t["arm"]: t for t in trials})
metrics = [
    ("Final disk", "MiB", lambda t: t["edited_bytes"] / 2**20),
    ("Device writes", "MiB", lambda t: t["flow_io"]["Bytes (Write)"] / 2**20),
    ("Device reads", "MiB", lambda t: t["flow_io"]["Bytes (Read)"] / 2**20),
    ("Create + first status", "ms", lambda t: median(
        r["combined_ms"] for r in t["rows"] if r["revision"] > 0 and r["repeat"] == 0
    )),
]
fig, axes = plt.subplots(1, 4, figsize=(12, 3.8))
colors = ["#526573", "#197153"]
for ax, (title, unit, measure) in zip(axes, metrics):
    for index, (arm, color) in enumerate(zip(("rpc-native", "rpc-direct"), colors)):
        paired = [measure(sample[arm]) for sample in samples]
        height = sum(paired) / len(paired)
        ax.bar(index, height, width=.57, color=color)
        ax.plot([index, index], [min(paired), max(paired)], color="#1e292e", lw=2)
        ax.annotate(f"{height:,.0f}", (index, max(paired)), xytext=(0, 6),
                    textcoords="offset points", ha="center", fontsize=12)
    ax.set_title(f"{title} ({unit})", loc="left", fontsize=11, weight="bold")
    ax.set_xticks([0, 1], ["T3 cache", "Anton"])
    ax.set_ylim(0, ax.get_ylim()[1] * 1.21)
    ax.yaxis.set_visible(False)
    ax.tick_params(length=0)
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
fig.subplots_adjust(left=.035, right=.985, top=.75, bottom=.22, wspace=.24)
fig.suptitle("Sharing changed pages in twelve T3 worktrees on APFS",
             x=.035, y=.98, ha="left", fontsize=17, weight="bold")
fig.text(.035, .025, "Two reversed runs on one Mac mini. Bars show the mean of the two trials. "
         "Latency covers the first request for each new sibling.", fontsize=9)
fig.savefig(folder / "comparison.png", dpi=150, facecolor="white")
