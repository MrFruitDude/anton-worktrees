"""Plot observed checkout-to-runnable time for both packaged T3 pairs."""
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import Patch


ROOT = Path(__file__).resolve().parent


def main():
    runs = json.loads((ROOT / "trial.json").read_text())["runs"]
    assert [run["policy"] for run in runs] == ["stock", "seed", "seed", "stock"]
    fig, ax = plt.subplots(figsize=(8.6, 3.9))
    colors = ["#23516b", "#82b7be"]
    for position, run in zip([3.1, 2.45, 1.35, 0.70], runs):
        total = run["total_create_status_build_run_ms"] / 1000
        first = run["worktrees"][0]["through_runnable_ms"] / 1000
        ax.barh(position, first, height=0.44, color=colors[0])
        ax.barh(position, total - first, height=0.44, left=first, color=colors[1])
        ax.text(total + 0.12, position, f"{total:.2f} s", va="center")
    ax.set_yticks([3.1, 2.45, 1.35, 0.70],
                  ["Pair 1  ·  Stock Cargo", "Private seed", "Pair 2  ·  Private seed", "Stock Cargo"])
    ax.set_xlim(0, 12.75)
    ax.set_ylim(0.2, 3.6)
    ax.set_xlabel("Elapsed seconds")
    ax.tick_params(axis="y", length=0)
    ax.spines[["top", "left", "right"]].set_visible(False)
    fig.suptitle("Four T3 worktrees from checkout to a runnable Rust app", x=0.04, y=0.98,
                 ha="left", fontsize=15, fontweight="bold")
    fig.legend([Patch(color=c) for c in colors], ["First worktree, including seed preparation", "Remaining three"],
               loc="upper left", bbox_to_anchor=(0.03, 0.91), ncols=2, frameon=False)
    fig.text(0.04, 0.025, "M1 Mac mini, APFS. T3’s native checkout cache served 3 of 4 requests in each arm.",
             fontsize=9)
    fig.tight_layout(rect=(0.015, 0.07, 1, 0.82))
    fig.savefig(ROOT / "checkout-through-build.png", dpi=165, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    main()
