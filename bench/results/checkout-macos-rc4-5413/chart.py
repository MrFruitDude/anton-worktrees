"""Plot repeated checkout RPCs from the corresponding packaged T3 run."""

import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
data = json.loads((root / "raw.json").read_text())
assert data["status"] == "COMPLETE"
arms = ("stock", "builtin", "anton")
labels = ("Stock T3", "T3 built-in cache", "Anton RC4")
fig, ax = plt.subplots(figsize=(8.2, 3.4))
for y, (arm, color) in enumerate(zip(arms, ("#8b969c", "#326367", "#425397"))):
    points = [
        c["ms"] for trial in data["trials"] if trial["arm"] == arm for c in trial["creates"][1:]
    ]
    assert len(points) == 6
    typical = median(points)
    ax.barh(y, typical, height=.42, color=color)
    ax.scatter(points, [y + .27] * len(points), s=12, color=color, alpha=.8)
    ax.text(typical + 28, y, f"{typical:,.0f} ms", va="center", fontsize=10)
ax.set_yticks(range(3), labels)
ax.set_ylim(2.6, -.5)
ax.set_xlim(0, 2350)
ax.set_xlabel("Repeat create RPC, milliseconds")
ax.set_title("Creating a 6,001-file worktree in T3", loc="left", fontweight="bold")
ax.spines[["top", "right", "left"]].set_visible(False)
ax.set_axisbelow(True)
ax.grid(axis="x", alpha=.18)
ax.tick_params(axis="y", length=0)
fig.subplots_adjust(left=.195, right=.97, top=.85, bottom=.28)
fig.text(.025, .045, "T3 nightly .5413 on APFS. Bars show medians. Dots show six requests across two fresh profiles.", fontsize=9)
fig.savefig(root / "repeat-create.png", dpi=150, bbox_inches="tight")
