"""Plot guest child CPU, including the Git children of the maintenance command."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent


def medians(data, layout=None):
    return [
        median(sum(phase["child_user_seconds"] + phase["child_system_seconds"]
                   for phase in row["phases"]) * 1000
               for row in data["runs"] if row["arm"] == arm
               and (layout is None or row["initial_layout"] == layout))
        for arm in ("git", "strata")
    ]


def released_figure():
    device = json.loads((ROOT / "device/released-source.json").read_text())
    storage = json.loads((ROOT / "package-t3.json").read_text())
    assert device["status"] == "COMPLETE" and storage["git_index_branch_status_and_bytes_preserved"]
    cpu = medians(device)
    elapsed = [median(sum(p["wall_ns"] for p in r["phases"]) / 1e6 for r in device["runs"]
                      if r["arm"] == arm) for arm in ("git", "strata")]
    data = [storage["unique_tracked_data_bytes_" + key] / 2**20 for key in ("before", "after")]
    fig, axes = plt.subplots(1, 2, figsize=(9.8, 3.9), gridspec_kw={"width_ratios": [1.3, 1]})
    fig.subplots_adjust(left=0.10, right=0.96, top=0.70, bottom=0.24, wspace=0.55)
    a, b = axes
    for y, column, color, label in ((0.17, 0, "#777e88", "RC5"), (-0.17, 1, "#08726b", "RC6")):
        bars = a.barh([1+y, y], [elapsed[column], cpu[column]], height=0.27, color=color, label=label)
        a.bar_label(bars, labels=[f"{v[column]:,.0f}" for v in (elapsed, cpu)], padding=4)
    a.set_yticks([1, 0], ["Elapsed", "CPU"])
    a.set_xlim(0, 1400)
    a.set_xlabel("Median milliseconds per sweep")
    a.set_title("Maintenance on 6,001 T3 files", loc="left", fontsize=12, pad=12)
    a.legend(frameon=False, ncol=2, bbox_to_anchor=(0, -0.27), loc="upper left", borderaxespad=0)
    bars = b.barh([1, 0], data, height=0.42, color=["#777e88", "#08726b"])
    b.bar_label(bars, labels=[f"{v:.2f}" for v in data], padding=4)
    b.set_xlim(0, 66)
    b.set_xlabel("Unique tracked data (MiB)")
    b.set_title("12 T3 worktrees plus source", loc="left", fontsize=12, pad=12)
    b.set_yticks([1, 0], ["Stock Git", "RC6"])
    for axis in axes:
        axis.spines[["top", "right", "left"]].set_visible(False)
        axis.tick_params(axis="y", length=0, pad=6)
        axis.set_axisbelow(True)
        axis.grid(axis="x", color="#dfdfdf", linewidth=0.6)
    fig.text(0.035, 0.91, "Anton Worktrees RC6 on Linux Btrfs", fontsize=17, fontweight="bold")
    fig.text(0.035, 0.825, "Four matched pairs on isolated devices (left). A separate repeated-checkout fixture (right).", fontsize=10)
    fig.savefig(ROOT / "released.png", dpi=145)
    plt.close(fig)


def main():
    source = json.loads((ROOT / "device/source-results.json").read_text())
    small = json.loads((ROOT / "device/results.json").read_text())
    layouts = sorted(set(row["initial_layout"] for row in small["runs"]))
    assert layouts == ["independent", "reflinked"]
    rows = [medians(source), *(medians(small, layout) for layout in layouts)]
    fig, ax = plt.subplots(figsize=(8.6, 3.85))
    fig.subplots_adjust(left=0.28, right=0.96, top=0.78, bottom=0.22)
    for shift, column, color, label in ((0.16, 0, "#777e88", "RC5"), (-0.16, 1, "#08726b", "Candidate")):
        heights = [2-index+shift for index in range(len(rows))]
        values = [row[column] for row in rows]
        bars = ax.barh(heights, values, height=0.25, color=color, label=label)
        ax.bar_label(bars, labels=[f"{value:.0f}" for value in values], padding=5, fontsize=10)
    ax.set_yticks([2, 1, 0], ["Public T3 source\n6,001 files", "Independent copies", "Reflinked copies"])
    ax.set_xlim(0, 750)
    ax.set_xlabel("Median child CPU per maintenance sweep (ms)")
    ax.grid(axis="x", color="#dfdfdf", linewidth=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(axis="y", length=0, pad=8)
    fig.text(0.035, 0.92, "CPU used by Linux worktree maintenance", fontsize=16, fontweight="bold")
    ax.legend(frameon=False, loc="upper right", ncol=2, bbox_to_anchor=(1.01, 1.22))
    fig.text(0.035, 0.035, "Isolated Btrfs guests. Four matched pairs for T3 source and two per copy layout.", fontsize=9, color="#424852")
    fig.savefig(ROOT / "worker-cpu.png", dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    main()
    released_figure()
