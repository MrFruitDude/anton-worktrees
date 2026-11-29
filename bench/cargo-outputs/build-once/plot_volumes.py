"""Chart retained bytes and time for sixteen complete offline Cargo release builds."""
import json
from pathlib import Path
from statistics import mean

import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent

def load_host(path, platform):
    runs = json.loads((ROOT / path).read_text())["runs"]
    assert [r["policy"] for r in runs] == ["stock", "seed", "seed", "stock"]
    result = {}
    for policy in ("stock", "seed"):
        kept, seconds = [], []
        for run in (r for r in runs if r["policy"] == policy):
            assert run["trees"] == 16
            if platform == "Btrfs":
                usage = run["retained"]
                kept.append(sum(usage["all_targets_and_optional_seed"].values()) - sum(usage["empty"].values()))
                seconds.append(run["wall_inclusive_ms"] / 1000)
            else:
                kept.append(run["retained_delta"])
                seconds.append(run["wall_ms"] / 1000)
        result[policy] = (mean(kept) / 1_000_000, mean(seconds))
    return result

def main():
    values = [
        load_host("device/zerocopy/worktrees-16/result.json", "Btrfs"),
        load_host("mac/zerocopy/trial16.json", "APFS"),
    ]
    figure, axes = plt.subplots(1, 2, figsize=(9, 3.8))
    colors = ["#556677", "#137358"]
    for index, (ax, title, unit) in enumerate(zip(axes, ["Disk retained", "Time for all 16 builds"], ["MB", "s"])):
        for os_index, row in enumerate(values):
            for route_index, route in enumerate(("stock", "seed")):
                y = 3 - 2 * os_index - route_index * 0.62
                value = row[route][index]
                ax.barh(y, value, height=0.48, color=colors[route_index])
                ax.text(value, y, f"  {value:.1f} {unit}", va="center", fontsize=9)
        maximum = max(v[r][index] for v in values for r in v)
        ax.set_xlim(0, maximum * 1.35)
        ax.set_ylim(0, 3.55)
        ax.set_yticks([2.69, 0.69], ["Linux\nBtrfs", "Mac\nAPFS"] if index == 0 else ["", ""])
        ax.set_title(title, loc="left", fontsize=13, fontweight="bold")
        ax.set_xticks([])
        ax.tick_params(axis="y", length=0)
        ax.spines[["left", "right", "top", "bottom"]].set_visible(False)
    figure.suptitle("16 Rust worktrees building the same release dependency", x=0.04, ha="left",
                    fontsize=15, fontweight="bold")
    handles = [plt.Rectangle((0,0),1,1,color=c) for c in colors]
    figure.legend(handles, ["Stock Cargo", "Private copy-on-write seed"], frameon=False, loc="upper left",
                  bbox_to_anchor=(0.03, 0.90), ncols=2, fontsize=10)
    figure.text(0.04, 0.04, "Means of two reversed trials per route. Source, registry, outputs and seed included. "
                "Dependency: zerocopy 0.8.66.", fontsize=9)
    figure.tight_layout(rect=(0.015, 0.10, 1, 0.80))
    figure.savefig(ROOT / "sixteen-builds.png", dpi=175, bbox_inches="tight")
    plt.close(figure)

if __name__ == "__main__":
    main()
