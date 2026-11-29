"""Render retained filesystem allocation from the two completed resize replays."""
import json
from pathlib import Path

from matplotlib import pyplot as plt

root = Path(__file__).resolve().parent
v2, v3 = [json.loads((root / f"v{n}-result.json").read_text()) for n in (2, 3)]
assert v2["state"] == v3["state"] == "complete"
assert v2["resize_manifest_sha256"] == v3["resize_manifest_sha256"]


def size(run, arm):
    return run["arms"][arm]["capacity"]["physical_used_bytes"] / 1_000_000


for arm in ["native", "archive_with_full_uppers"]:
    assert size(v2, arm) == size(v3, arm)
metadata = json.loads((root / "../path-changes/metadata/peer-result.json").read_text())
assert metadata["state"] == "complete"
qualified = metadata["versions"]["v5"]["capacity"]["physical_used_bytes"] / 1_000_000
assert qualified == size(v3, "archive_with_checkpoint")
labels = ["Native Git worktrees", "Archive with full edited files",
          "Checkpoint with file deltas", "Reuse with edited-file metadata"]
amounts = [size(v3, "native"), size(v3, "archive_with_full_uppers"),
           size(v2, "archive_with_checkpoint"), qualified]
fig, ax = plt.subplots(figsize=(8.4, 3.75), layout="constrained")
bars = ax.barh(labels, amounts, color=["#596A79", "#718D98", "#3E827E", "#117263"], height=.58)
ax.bar_label(bars, labels=[f"{v:.1f} MB" for v in amounts], padding=5)
ax.set(xlim=(0, 1000), xlabel="Occupied Btrfs space including Git and writable layers (decimal MB)")
ax.invert_yaxis()
ax.set_title("12 worktrees after 155 build outputs changed size", loc="left",
             fontsize=14, fontweight="bold", pad=12)
ax.spines[["top", "right", "left"]].set_visible(False)
ax.tick_params(axis="y", length=0)
fig.savefig(root / "storage.png", dpi=180)
