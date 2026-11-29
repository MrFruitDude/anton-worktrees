"""Plot the paired discovery benchmark and the private Btrfs device results."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

here = Path(__file__).resolve().parent
timings = json.loads((here / "released-timings.json").read_text())["scenarios"]
trials = json.loads((here / "device/released.json").read_text())["runs"]
fig, axes = plt.subplots(1, 2, figsize=(9.3, 4.3))
colors = ("#556878", "#007D6F")


def bars(ax, names, old, new, unit):
    for i, (values, color) in enumerate(zip((old, new), colors)):
        positions = [n + (i - 0.5) * 0.36 for n in range(len(names))]
        rectangles = ax.bar(positions, values, width=0.32, color=color)
        ax.bar_label(rectangles, fmt="%.1f" if unit == "ms" else "%.0f", padding=3, fontsize=9)
    ax.set_xticks(range(len(names)), names)
    ax.set_ylabel(unit)
    ax.set_ylim(0, max(old + new) * 1.18)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.16)
    ax.set_axisbelow(True)


scenarios = ["negative", "mixed", "all-positive"]


def timing(arm):
    return [timings[name]["summary"]["wall_ns"][arm + "_median"] / 1e6 for name in scenarios]


def writes(arm):
    return [median(r["total"]["write_bytes"] for r in trials if r["arm"] == arm
                   and r["cache"] == "fresh" and r["flush"] == schedule) / 1024
            for schedule in ["end", "each"]]


bars(axes[0], ["Empty leaves", "Mixed", "All markers"], timing("baseline"), timing("candidate"), "ms")
bars(axes[1], ["Flush at end", "Flush each pass"], writes("baseline"), writes("candidate"), "KiB")
axes[0].set_title("Discovery time", loc="left")
axes[1].set_title("Device writes for five passes", loc="left")
fig.legend(axes[0].containers[:2], ["RC4", "RC5"], ncol=2, frameon=False,
           loc="upper right", bbox_to_anchor=(0.97, 0.99))
fig.suptitle("Finding Git worktrees on Linux Btrfs", x=0.075, ha="left", fontweight="bold")
fig.text(0.075, 0.035, "Downloaded Linux x86-64 packages. Time uses 8 pairs per fixture. Writes use 4 cold guest pairs per flush schedule.",
         fontsize=8, color="#42505B")
fig.tight_layout(rect=(0.01, 0.09, 0.99, 0.89))
fig.savefig(here / "discovery.png", dpi=170)

# Use the middle whole request for each route, preserving its actual phase times.
fig, ax = plt.subplots(figsize=(9, 3.2))
for i, filename in enumerate(["trace.json", "anton-trace.json"]):
    trace = json.loads((here / "mac-holdout" / filename).read_text())
    warm = sorted(trace["trial"]["creates"][1:], key=lambda row: row["ms"])
    create = warm[len(warm) // 2]
    matches = [event for event in trace["git_events"] if event["index"] == create["index"]
               and event["command"] == "update-index" and event["exit_ms_from_rpc_return"] <= 0]
    assert len(matches) == 1
    refresh = matches[0]["duration_ms"]
    other = create["ms"] - refresh
    ax.barh(i, other, height=0.36, color="#6C7983", label="Other request work" if i == 0 else None)
    ax.barh(i, refresh, left=other, height=0.36, color="#A74136", label="Git index refresh" if i == 0 else None)
    count = matches[0]["index_refresh_counters"]["refresh/sum_scan"]
    ax.annotate(f"{refresh:,.0f} ms refresh · {count:,} entries scanned", (0, i - 0.26),
                va="center", fontsize=9, color="#563634")
    ax.annotate(f"  {create['ms']:,.0f} ms", (create["ms"], i), va="center", fontsize=10)

ax.set(yticks=[0, 1], yticklabels=["T3 cache", "Anton RC5"], ylim=(1.45, -0.55),
       xlabel="Time until T3 returned the new worktree (ms)")
ax.set_xlim(0, ax.get_xlim()[1] * 1.12)
ax.spines[["top", "right", "left"]].set_visible(False)
ax.legend(ncol=1, loc="upper right", frameon=False)
ax.set_title("Where the Mac checkout time went", loc="left", fontweight="bold")
fig.tight_layout(rect=(0, 0.08, 1, 1))
fig.text(0.06, 0.025, "T3 nightly .5452 on an M1 Mac mini. Median of three traced warm requests per route on 6,001 source files.",
         fontsize=8, color="#42505B")
fig.savefig(here / "mac-refresh.png", dpi=170)
