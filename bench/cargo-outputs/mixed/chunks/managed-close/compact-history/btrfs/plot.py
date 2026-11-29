"""Plot scoped physical data and duplicated private metadata from the Btrfs run."""
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.ticker import MultipleLocator

HERE = Path(__file__).resolve().parent
data = json.loads((HERE / "result.json").read_text())


def mib(arm):
    return data[arm]["on_disk"]["scoped_physical_bytes"] / (1024**2)


fig, ax = plt.subplots(figsize=(9.6, 5.4))
fig.subplots_adjust(left=0.30, right=0.94, top=0.71, bottom=0.22)
fig.text(0.04, 0.91, "Native reflinks and Anton on the same Btrfs volume",
         fontsize=17, weight="bold", color="#152840")
fig.text(0.04, 0.82, "Four worktrees, one Rust library, current state plus two writable rollbacks",
         fontsize=11, color="#344b62")
for offset, label, color, arms in [
    (0.14, "Native reflinks", "#546983", ["native_three_views", "native_after_private_write", "native_after_private_write"]),
    (-0.14, "Anton checkpoints", "#156799", ["anton_compact_three_views", "anton_after_private_write", "anton_settled_three_views"]),
]:
    values = [mib(arm) for arm in arms]
    bars = ax.barh([2 + offset, 1 + offset, offset], values, height=0.24, label=label, color=color)
    ax.bar_label(bars, labels=[f"{n:.2f} MiB" for n in values], padding=6, fontsize=10)
ax.set_yticks([2, 1, 0], ["After checkpointing", "After a write to a rollback", "After close and retirement\nof its old writable layer"])
ax.set_xlim(0, max(mib("anton_after_private_write"), mib("native_after_private_write")) * 1.17)
ax.xaxis.set_major_locator(MultipleLocator(2))
ax.grid(axis="x", color="#d7e0e8", lw=0.8)
ax.set_axisbelow(True)
ax.tick_params(axis="both", length=0, pad=6, labelcolor="#344b62")
for spine in ax.spines.values():
    spine.set_visible(False)
ax.legend(loc="upper left", bbox_to_anchor=(0, -0.12), ncol=2, frameon=False, fontsize=10)
fig.text(0.04, 0.045, "Counts unique data and private filesystem-tree metadata. The last native bar repeats the after-write reference.",
         fontsize=8.5, color="#425972")
fig.savefig(HERE / "capacity.png", dpi=150, facecolor="white")
