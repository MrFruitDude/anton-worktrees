"""Plot occupied Btrfs space, including both private writable layers and Git metadata."""
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

root = Path(__file__).resolve().parent
data = json.loads((root / "reverse.json").read_text())
assert data["state"] == "COMPLETE"
stock, packed = [[p["capacity"]["physical_used_bytes"] / 1e6 for p in data["runs"][arm]["phases"]]
                 for arm in ("stock", "mount")]
fig, ax = plt.subplots(figsize=(8.2, 3.9), layout="constrained")
labels = ["Fresh worktrees", "12 edited artifacts", "165 edited artifacts"]
pos = np.arange(len(labels))
for offset, sizes, color, label in [(-0.18, stock, "#536777", "Native files"),
                                     (0.18, packed, "#087F70", "Archive + writable layers")]:
    bars = ax.bar(pos + offset, sizes, 0.34, color=color, label=label)
    ax.bar_label(bars, fmt="%.1f", padding=3, fontsize=10)
ax.set_title("A one-byte write can copy up an entire Rust artifact", loc="left", weight="bold")
ax.set_ylabel("Occupied Btrfs space (MB)")
ax.set_ylim(0, max(stock) * 1.19)
ax.set_xticks(pos, labels)
ax.spines[["top", "right"]].set_visible(False)
ax.legend(loc="upper right", frameon=False, ncol=2)
fig.savefig(root / "writable-storage.png", dpi=160)
