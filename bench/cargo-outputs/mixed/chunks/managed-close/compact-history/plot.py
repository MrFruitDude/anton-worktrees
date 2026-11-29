"""Plot the disk space occupied by three independently writable views."""
import json
from pathlib import Path

import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
physical = json.loads((root / "result.json").read_text())["physical"]
bars = [
    ("Native copies", "stock_three_views", "#536884"),
    ("Anton with native rollback layers", "native_rollback_retention", "#6792C0"),
    ("Anton with compact rollback layers", "compact_rollback_retention", "#1768A9"),
]
fig, ax = plt.subplots(figsize=(9.5, 3.7), dpi=150)
fig.subplots_adjust(left=0.32, right=0.93, top=0.76, bottom=0.26)
ax.set_axisbelow(True)
ax.grid(axis="x", color="#E1E8EF")
for i, (label, key, color) in enumerate(bars):
    size = physical[key]["allocated_bytes"] / (1 << 20)
    ax.barh(i, size, height=0.52, color=color)
    ax.annotate(f"{size:.2f} MiB", (size, i), xytext=(5, 0), textcoords="offset points",
                va="center", color="#152339", weight="bold", fontsize=10)
ax.set_yticks(range(len(bars)), [row[0] for row in bars])
ax.invert_yaxis()
ax.set_xlim(0, 210)
ax.tick_params(axis="both", length=0, pad=6, labelcolor="#334D67")
for spine in ax.spines.values():
    spine.set_visible(False)
fig.text(0.045, 0.91, "Keeping two writable rollback views", fontsize=19, weight="bold", color="#152339")
fig.text(0.045, 0.83, "Four Linux Git worktrees, measured ext4 allocation for the same three views", fontsize=11)
fig.text(0.045, 0.08, "Includes Git metadata, checkpoint data, native layers and saved page profiles. "
         "Source staging and RAM are excluded.", fontsize=8.5, color="#43566A")
fig.savefig(root / "capacity.png")
plt.close(fig)
