"""Render retained allocation and process CPU for the three verified public trials."""
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

root = Path(__file__).resolve().parent
runs = json.loads((root / "results.json").read_text())["runs"]
extra = json.loads((root / "shared-results.json").read_text())["run"]
assert [r["arm"] for r in runs] == ["stock", "snapshot"]
rows = [*runs, extra]
assert all(r["verified"] and r["manifests"] == rows[0]["manifests"] for r in rows)

fig, (space, cpu) = plt.subplots(1, 2, figsize=(10.2, 3.9), gridspec_kw={"width_ratios": [1.55, 1]})
labels = ["Stock Git", "Snapshot", "Snapshot with\nshared seed"]
for i, row in enumerate(rows):
    c = row["capacity"]
    fixed = (c["source"]["total"] - c["empty"]["total"]) / 1e6
    extra = (c["final"]["total"] - c["source"]["total"]) / 1e6
    space.barh(i, fixed, height=.48, color="#b5c2c9", label="Catalog and source" if i == 0 else "")
    space.barh(i, extra, left=fixed, height=.48, color="#197863", label="Seed and worktrees" if i == 0 else "")
    space.text(fixed + extra + 35, i, f"{fixed + extra:,.0f}", va="center", fontsize=10)
    used = sum(r[p]["process_cpu_seconds"] for r in row["phases"]["checkout"] for p in ("create", "first_status"))
    cpu.barh(i, used, height=.48, color="#386786")
    cpu.text(used + .8, i, f"{used:.1f}", va="center", fontsize=10)
space.set(xlim=(0, 2400), xticks=[0,500,1000,1500,2000], xlabel="Decimal MB above the empty Btrfs volume")
cpu.set(xlim=(0,53), xticks=[0,10,20,30,40,50], xlabel="Process CPU seconds")
for ax, title in ((space, "Retained storage"), (cpu,"Create and first Git status")):
    ax.set_title(title, loc="left", fontweight="bold", fontsize=12)
    ax.set_ylim(2.6,-.6)
    ax.set_yticks(range(3),labels if ax is space else [])
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#e3e8eb")
    ax.spines[["right","top","left"]].set_visible(False)
    ax.tick_params(axis="y",length=0)
space.legend(frameon=False,loc="lower left",bbox_to_anchor=(-.01,-.5),ncol=2,fontsize=9)
fig.subplots_adjust(left=.15, right=.98, bottom=.36, top=.86, wspace=.2)
fig.text(.015,.028,"13 checkouts of the public T3 source. One guest per configuration. CPU covers 12 linked checkouts and excludes seed preparation.",fontsize=9)
fig.savefig(root / "comparison.png", dpi=150, bbox_inches="tight")
