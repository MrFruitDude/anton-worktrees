"""Plot independently measured 40-tree cold and prepared T3 APFS trials."""

from pathlib import Path
import json

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator

here = Path(__file__).resolve().parent
cold = json.loads((here.parent / "checkout-macos-rc3/forty/isolated-home/summary.json").read_text())
prepared = json.loads((here / "summary.json").read_text())
rows = [
    ("Cold start · Homebrew", cold["arms"], "total_above_empty_bytes",
     [("Stock", "stock"), ("Built-in", "builtin"), ("Anton RC3", "anton")]),
    ("Prepared caches · Apple tools", prepared["arms"], "above_empty_bytes",
     [("Stock", "stock"), ("Built-in", "builtin"), ("Anton RC4", "exact"),
      ("Source-sharing prototype", "candidate")])
]
fig, axes = plt.subplots(1, 2, figsize=(11.2, 4.6))
colors = {"stock": "#afb7be", "builtin": "#326367", "exact": "#586690",
          "anton": "#586690", "candidate": "#29946d"}
for ax, (title, arms, key, series) in zip(axes, rows):
    stock = arms["stock"][key]
    for i, (label, arm) in enumerate(series):
        amount = arms[arm][key] / 1e6
        ax.bar(i, amount, .56, color=colors[arm])
        ax.text(i, amount+85, f"{amount:,.0f}", ha="center", fontsize=10)
    ax.axhline(stock/1e7, color="#50575b", lw=.85, ls="--")
    ax.set_xticks(range(len(series)), [label.replace("Source-sharing prototype","Source-sharing\nprototype") for label,_ in series])
    ax.set_title(title, loc="left", fontsize=12, weight="bold")
    ax.set_ylim(0, 6100)
    ax.yaxis.set_major_locator(MaxNLocator(4))
    ax.grid(axis="y", alpha=.16)
    ax.set_axisbelow(True)
    ax.spines[["top","right","left"]].set_visible(False)
    ax.tick_params(axis="both", length=0)
axes[0].set_ylabel("Whole APFS volume above empty, MB")
fig.suptitle("Storage for 40 linked worktrees of the same public T3 source", x=.055, ha="left", weight="bold", fontsize=15)
fig.subplots_adjust(left=.08,right=.975,bottom=.29,top=.8,wspace=.18)
fig.text(.055,.105,"Dashed line marks one tenth of stock. Each column uses its own matched stock baseline. MB is decimal.",fontsize=9)
fig.text(.055,.052,"T3 .5399 · 6,001 files per worktree · Private runtime home off-volume · One volume per route and workload.",fontsize=9)
fig.savefig(here / "forty-comparison.png",dpi=150,bbox_inches="tight")
