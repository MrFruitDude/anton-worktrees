"""Render the first actual read and the first warm T3 request from the raw trials."""

import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt

root = Path(__file__).resolve().parent
writer = json.loads((root / "writer-apfs.json").read_text())["samples"]
app = json.loads((root / "t3-mac.json").read_text())["profiles"]
assert len(writer) == 16 and len(app) == 10
colors = {"Plain Anton": "#6c7885", "First handoff": "#08766b", "T3 cache": "#3865a5",
          "Stock Git": "#acbac4"}
labels = {"fresh-clone": "Plain Anton", "fresh-handoff": "First handoff",
          "plain": "Plain Anton", "writer": "First handoff", "builtin": "T3 cache", "stock": "Stock Git"}
figure, axes = plt.subplots(1, 2, figsize=(10.4, 3.8), constrained_layout=True)
plots = [
    ("First read of 32 MiB on APFS", "Read before Git status, 2 trials per route",
     [(labels[k], median(x["phases"]["read"]["ms"] for x in writer if x["arm"] == k and x["read_first"]))
      for k in ("fresh-clone", "fresh-handoff")]),
    ("First repeat checkout in packaged T3", "6,001 source files, 2 profiles per route",
     [(labels[k], median(x["creates"][1]["ms"] for x in app if x["variant"] == k))
      for k in ("plain", "writer", "stock", "builtin")])
]
for axis, (title, description, values) in zip(axes, plots):
    names, times = zip(*values)
    bars = axis.barh(names, times, height=.55, color=[colors[n] for n in names])
    axis.invert_yaxis()
    axis.set_xlim(0, max(times) * 1.28)
    axis.set_title(title, loc="left", fontsize=13, weight="bold", pad=28)
    axis.text(0, 1.025, description, transform=axis.transAxes, color="#46515a", fontsize=9)
    axis.bar_label(bars, labels=[f"{t:,.1f}" if t < 100 else f"{t:,.0f}" for t in times], padding=5)
    axis.set_xlabel("Milliseconds, median")
    axis.tick_params(axis="both", length=0)
    axis.grid(axis="x", alpha=.18)
    axis.set_axisbelow(True)
    for edge in axis.spines.values():
        edge.set_visible(False)
figure.savefig(root / "first-use.png", dpi=160, facecolor="white")
