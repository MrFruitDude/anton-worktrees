"""Show retained APFS allocation for the complete 40-worktree benchmark."""

import hashlib
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


root = Path(__file__).resolve().parent
summary = json.loads((root / "summary.json").read_text())
raw = (root / "raw.json").read_bytes()
assert hashlib.sha256(raw).hexdigest() == summary["raw_sha256"]
assert json.loads(raw)["status"] == "COMPLETE"
names = {"stock": "Stock T3", "builtin": "T3 built-in", "anton": "Anton RC3"}
ordered = [summary["arms"][arm] for arm in names]
assert all(row["linked_worktrees"] == 40 for row in ordered)
baseline = [row["source_profile_above_empty_bytes"] / 1e9 for row in ordered]
added = [row["increment_over_source_profile_bytes"] / 1e9 for row in ordered]
total = [row["total_above_empty_bytes"] / 1e9 for row in ordered]

fig, ax = plt.subplots(figsize=(9.6, 4.1))
ax.barh(range(3), baseline, height=0.48, color="#acbbc2", label="Source and profile")
ax.barh(range(3), added, left=baseline, height=0.48, color="#286c75", label="Growth during 40 checkouts, including runtime home")
for i, size in enumerate(total):
    ax.text(size + .08, i, f"{size:.3f} GB", va="center", fontweight="bold")
ax.set_yticks(range(3), names.values())
ax.set_xlim(0, 6.3)
ax.set_ylim(2.6, -.6)
ax.set_xlabel("Retained APFS allocation above an empty volume (decimal GB)")
ax.set_title("40 linked worktrees from the same 6,001-file Git revision", loc="left", pad=17, fontweight="bold")
ax.tick_params(axis="y", length=0)
ax.spines[["top", "right", "left"]].set_visible(False)
ax.set_axisbelow(True)
ax.grid(axis="x", alpha=.25)
ax.legend(loc="lower right", frameon=False)
fig.subplots_adjust(left=.17, bottom=.26, top=.84, right=.97)
fig.text(.035, .075, "One remounted private volume per arm. All 120 checkouts passed content, mode, branch and index checks.", fontsize=9)
fig.savefig(root / "capacity.png", dpi=150, bbox_inches="tight")
