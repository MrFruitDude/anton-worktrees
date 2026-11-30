"""Plot matched seed verification trials from the published guest counters."""
import json
from pathlib import Path

import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
result = json.loads((root / "matched.json").read_text())
assert result["status"] == "COMPLETE"
rows = {(r["pair"], r["arm"]): r for r in result["runs"]}
assert all(r["donor"]["verified_bytes"] == 91789962 for r in rows.values())
fig, axes = plt.subplots(1, 2, figsize=(8, 3.3), layout="constrained")
for ax, (field, title) in zip(axes, (("command_ms", "Seed preparation"), ("cpu_ms", "CPU time"))):
    for n, (arm, label, color) in enumerate((("fused", "Fused", "#617287"), ("stream", "Single read", "#148078"))):
        values = [rows[i, arm]["warm"][field] / 1000 for i in range(2)]
        bars = ax.bar([i + (n - .5) * .38 for i in range(2)], values, width=.35, label=label, color=color)
        ax.bar_label(bars, fmt="%.2f", padding=2, fontsize=9)
    ax.set(title=title, ylabel="Seconds", xticks=[0, 1], xticklabels=["Pair 1", "Pair 2"])
    ax.margins(y=.22)
    ax.spines[["top", "right"]].set_visible(False)
axes[0].legend(frameon=False, loc="upper left", ncol=2, fontsize=8)
fig.suptitle("Btrfs seed validation at equal coverage", fontsize=14)
fig.savefig(root / "matched.png", dpi=160)
