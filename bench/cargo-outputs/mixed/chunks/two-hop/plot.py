"""Compare the archived Cargo layouts with the same native worktree control."""
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

here = Path(__file__).resolve().parent

def sizes(path, arm):
    data = json.loads(path.read_text())
    assert data["state"] == "COMPLETE"
    return np.array([phase["capacity"]["physical_used_bytes"] / 1e6 for phase in data["runs"][arm]["phases"]])

stock = sizes(here / "capacity.json", "stock")
one = sizes(here / "../capacity/reverse.json", "mount")
two = sizes(here / "capacity.json", "mount")
fig, ax = plt.subplots(figsize=(8.6, 4.0), layout="constrained")
y = np.arange(3)
for off, values, label, color in [(-0.17, one, "One reference", "#507188"), (0.17, two, "Up to two references", "#00755F")]:
    bars = ax.barh(y + off, stock / values, 0.29, label=label, color=color)
    ax.bar_label(bars, labels=[f"{a:.2f}×" for a in stock / values], padding=4, fontsize=10)
ax.set_xlim(0, max(stock / two) * 1.14)
ax.set_yticks(y, ["Fresh worktrees", "12 edited artifacts", "165 edited artifacts"])
ax.invert_yaxis()
ax.axvline(10, lw=1, ls="--", color="#676767")
ax.set_title("How much less disk do 12 worktrees use?", loc="left", weight="bold")
ax.set_xlabel("Native occupied space divided by archive + writable layers")
ax.spines[["top","right"]].set_visible(False)
handles, names = ax.get_legend_handles_labels()
fig.legend(handles, names, loc="outside lower center", ncols=2, frameon=False)
fig.savefig(here / "capacity.png", dpi=160)
