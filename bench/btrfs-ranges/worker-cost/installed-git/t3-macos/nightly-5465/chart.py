"""Render paired block medians from checkout and browser measurements."""
from pathlib import Path
import json
from statistics import median
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
names = {"stock": "Stock Git", "builtin": "T3 cache", "rc6": "Anton RC6", "rc7": "Anton RC7"}
colors = {"stock": "#535e70", "builtin": "#3062af", "rc6": "#8a8f98", "rc7": "#09796a"}
fig, panels = plt.subplots(1, 2, figsize=(9, 3.9), gridspec_kw={"width_ratios": [1.2, 1]})
for ax, source in zip(panels, ["checkouts.json", "ui.json"]):
    raw = json.loads((HERE / source).read_text())
    assert raw["status"] == "COMPLETE"
    is_create = source == "checkouts.json"
    arms = list(names) if is_create else ["builtin", "rc6", "rc7"]
    for pos, arm in enumerate(arms):
        profiles = sorted((p for p in raw["profiles"] if p["arm"] == arm), key=lambda p:p["block"])
        assert [p["block"] for p in profiles] == [1, 2]
        samples = [[v["create_and_status_ms"] for v in p["creates"][1:]] if is_create
                   else [v["ms"] for v in p["warm"]] for p in profiles]
        assert all(len(s) == (3 if is_create else 12) for s in samples)
        values = list(map(median, samples))
        ax.plot(values, [pos, pos], color=colors[arm], lw=1.6, zorder=2)
        for i, value in enumerate(values):
            ax.scatter(value, pos, facecolor=colors[arm] if i == 0 else "white",
                       edgecolor=colors[arm], zorder=3+i, s=32)
        ax.annotate(f"{values[0]:.1f} / {values[1]:.1f}", (max(values), pos),
                    xytext=(7, 0), textcoords="offset points", va="center", fontsize=9)
    ax.set_yticks(list(range(len(arms))), [names[x] for x in arms])
    ax.set_ylim(len(arms)-0.4, -0.6)
    ax.grid(axis="x", alpha=0.2)
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(axis="y", length=0)
    ax.set_xlim((140, 302) if is_create else (36, 60))
    ax.set_xlabel("Milliseconds")
    ax.set_title("Checkout + first status" if is_create else "Open an existing thread", loc="left", fontsize=12)
fig.suptitle("Git worktrees in packaged T3 on a Mac mini", x=0.06, ha="left", fontsize=16, weight="bold")
fig.subplots_adjust(left=.12, right=.98, top=.77, bottom=.24, wspace=.42)
fig.text(.06,.055,"Each dot is one block median. Block 2 reversed the run order. T3 nightly .5465, eight source files on APFS.",fontsize=9)
fig.savefig(HERE / "comparison.png", dpi=160, facecolor="white")
