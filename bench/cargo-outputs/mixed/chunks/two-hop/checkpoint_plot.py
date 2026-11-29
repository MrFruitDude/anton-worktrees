"""Plot observed scoped storage through an edited worktree's checkpoint and reopening."""
import json
from pathlib import Path

import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
capacity = json.loads((root / "capacity.json").read_text())
checkpoint = json.loads((root / "../upper-checkpoint/v5-mount-result.json").read_text())
assert capacity["state"] == checkpoint["status"] == "COMPLETE"
real = json.loads((root / "../recorded-replacements/mount-result.json").read_text())
assert real["state"] == "complete"
observed = [
    ("Native worktrees", capacity["runs"]["stock"]["phases"][2]["capacity"]["physical_used_bytes"]),
    ("Fresh mounted worktrees", capacity["runs"]["mount"]["phases"][0]["capacity"]["physical_used_bytes"]),
    ("165 files edited", checkpoint["pre_checkpoint_btrfs"]["physical_used_bytes"]),
    ("165 edits, reopened", checkpoint["checkpoint_remount"]["empty_uppers_btrfs_capacity_all_layers"]["physical_used_bytes"]),
    ("101 real replacements, reopened", real["arms"]["checkpoint"]["capacity"]["physical_used_bytes"]),
]
fig, ax = plt.subplots(figsize=(8.6, 4.1), layout="constrained")
bars = ax.barh([label for label, _ in observed], [b / 1e6 for _, b in observed],
               color=["#566A7C", "#08786A", "#2F9888", "#08786A", "#08786A"], height=.62)
ax.bar_label(bars, fmt="%.1f MB", padding=5, fontsize=10)
ax.set_xlim(0, 1020)
ax.invert_yaxis()
ax.set_title("Space used by 12 worktrees’ Rust build outputs", loc="left", weight="bold")
ax.set_xlabel("Occupied space on matched Btrfs images, including Git and writable layers")
ax.spines[["right","top"]].set_visible(False)
fig.savefig(root / "checkpoint.png", dpi=160)
