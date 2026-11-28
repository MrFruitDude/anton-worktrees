"""Plot the downloaded RC3 holdout from the complete packaged T3 RPC record."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
record = json.loads((root / "raw.json").read_text())
assert record["status"] == "COMPLETE" and len(record["trials"]) == 6
colors = ["#91a1aa", "#376987", "#267965"]
fig, axes = plt.subplots(1, 2, figsize=(10.2, 4.1), gridspec_kw={"wspace": .38})
labels = ["Stock T3", "Built-in cache", "Anton RC3"]
for i, arm in enumerate(("stock", "builtin", "anton")):
    trials = [r for r in record["trials"] if r["arm"] == arm]
    repeated = [c for r in trials for c in r["creates"][1:]]
    assert len(repeated) == 6 and all(c["observed_cache_hit"] == (arm != "stock") for c in repeated)
    timings = [r["ms"] for r in repeated]
    storage = [r["creates"][-1]["storage"]["unique_file_data_bytes"]/1e6 for r in trials]
    assert storage[0] == storage[1]
    axes[0].barh(i, median(timings), height=.48, color=colors[i])
    axes[0].scatter(timings, [i+(.1 if j%2 else -.1) for j in range(6)], s=18, color="white",
                    edgecolor="#253843", linewidth=.7, zorder=4)
    axes[0].text(median(timings), i-.31, f"{median(timings):,.0f}", ha="right", va="center", fontsize=9)
    axes[1].barh(i, storage[0], height=.48, color=colors[i])
    axes[1].text(storage[0]+10, i, f"{storage[0]:.2f}", va="center", fontsize=10)
for ax, title, unit in zip(axes, ["Warm checkout", "Retained file data"], ["RPC latency in milliseconds", "Decimal MB across source, four checkouts and cache"]):
    ax.set_yticks(range(3), labels)
    ax.set_ylim(2.55, -.6)
    ax.set_title(title, loc="left", fontweight="bold")
    ax.set_xlabel(unit, fontsize=9)
    ax.set_axisbelow(True)
    ax.grid(axis="x",color="#e2e8ec")
    ax.spines[["right","top","left"]].set_visible(False)
    ax.tick_params(axis="y",length=0)
axes[1].set_xlim(0,790)
fig.subplots_adjust(left=.14, right=.96, top=.84, bottom=.29)
fig.text(.035,.1,"6,001 public files on Apple Silicon APFS. Dots show six repeated creates. Latency bars show medians.",fontsize=9)
fig.text(.035,.047,"Storage counts each APFS clone identifier once. Both profile blocks returned identical allocations.",fontsize=9)
fig.savefig(root / "comparison.png",dpi=150,bbox_inches="tight")
