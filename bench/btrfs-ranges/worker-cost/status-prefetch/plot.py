"""Compare measured Linux first-status time and Btrfs allocation."""
from pathlib import Path
from statistics import median
import json
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
guest = json.loads((HERE / "results.json").read_text())
t3 = json.loads((HERE / "t3/results.json").read_text())
assert guest["status"] == t3["status"] == "COMPLETE"
fig, axes = plt.subplots(1, 3, figsize=(10.2, 3.6))
headings = ["Native create + status", "Packaged T3 create + status", "After twelve worktrees"]
units = ["Seconds", "Seconds", "Decimal MB"]
arms = [("stock", "Stock Git", "#535e70"), ("rc7", "RC7", "#3062af"),
        ("parallel", "Concurrent reads", "#09796a")]
for ax, title, unit, panel in zip(axes, headings, units, range(3)):
    for pos, (arm, name, color) in enumerate(arms):
        if panel == 1:
            profiles = sorted((r for r in t3["profiles"] if r["arm"] == arm), key=lambda r:r["block"])
            vals = [median(c["create_and_status_ms"] for c in r["creates"][1:])/1000 for r in profiles]
        else:
            runs = sorted((r for r in guest["runs"] if r["arm"] == arm), key=lambda r:r["pair"])
            if panel == 0:
                vals = [median(c["through_status_ns"] for c in r["checkouts"])/1e9 for r in runs]
            else:
                vals = [(sum(r["volumes"]["linked_worktrees"]["used"].values())
                        -sum(r["volumes"]["empty"]["used"].values()))/1e6 for r in runs]
        assert len(vals) == 2
        ax.plot([pos-.12,pos+.12],vals, color=color, lw=1.5, zorder=2)
        for i, v in enumerate(vals):
            ax.scatter(pos+(-.12 if i==0 else .12), v, facecolor=color if i==0 else "white",
                       edgecolor=color, s=33, zorder=3)
        ax.annotate(" / ".join(format(v, ".2f" if panel<2 else ".0f") for v in vals),
                    (pos,max(vals)), xytext=(0,8), textcoords="offset points",ha="center",fontsize=8)
    ax.set_xticks(range(3), ["Stock", "RC7", "Reads"])
    ax.set_xlim(-.55,2.55)
    ax.set_ylim(0, [3.1,2.7,920][panel])
    ax.set_title(title, fontsize=11)
    ax.set_ylabel(unit)
    ax.grid(axis="y",alpha=.2)
    ax.spines[["top","right"]].set_visible(False)
fig.suptitle("First-status read-ahead on 6,001 T3 source files", x=.04,ha="left",weight="bold",fontsize=15)
fig.subplots_adjust(left=.075,right=.97,top=.77,bottom=.24,wspace=.38)
fig.text(.04,.045,"Filled and open dots show two reversed blocks. Left and right panels use private Btrfs guests. Center uses packaged T3 .5465.",fontsize=8.5)
fig.savefig(HERE / "comparison.png",dpi=170,facecolor="white")
