"""Render the pull request's before-and-after storage figure from recorded measurements."""

import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "results"


def storage_samples():
    apfs = json.loads((DATA / "apfs-40.json").read_text())
    ledger = {
        method: median(row["repository_and_worktrees_bytes"] for trial in apfs["rounds"]
                       for row in trial if row["method"] == method) / 1e9
        for method in ("stock", "strata")
    }
    btrfs = json.loads((DATA / "t3-linux-background.json").read_text())
    return [
        ("macOS · APFS", "40 linked worktrees at the same commit",
         "Whole repository, indexes and seed", "GB",
         ledger["stock"], ledger["strata"]),
        ("Linux · Btrfs", "12 T3 worktrees across four revisions",
         "Tracked data extents, including the main checkout", "MiB",
         btrfs["unique_physical_extent_bytes_before"] / 2**20,
         btrfs["unique_physical_extent_bytes_after"] / 2**20),
    ]


def render():
    fig, axes = plt.subplots(2, 1, figsize=(8.2, 5.2), facecolor="white")
    fig.subplots_adjust(left=.19, right=.87, top=.75, bottom=.10, hspace=1.65)
    fig.text(.04, .95, "Disk space used by Git worktrees", color="#17272d",
             size=19, weight="bold", va="top")
    for ax, (system, workload, scope, unit, before, after) in zip(axes, storage_samples()):
        pos = ax.get_position()
        fig.text(.04, pos.y1+.083, system, fontsize=13, weight="bold", color="#17272d")
        fig.text(.04, pos.y1+.036, workload + "  ·  " + scope, fontsize=9, color="#44565e")
        ax.barh([1, 0], [before, after], height=.54, color=["#647884", "#00796e"])
        ax.set_yticks([1, 0], labels=["Stock Git", "Anton reference"])
        ax.set_xlim(0, before*1.07)
        for y, x in [(1, before), (0, after)]:
            amount = f"{x:.2f}".rstrip("0").rstrip(".")
            ax.annotate(f"{amount} {unit}", (x, y), xytext=(6,0), textcoords="offset points",
                        va="center", color="#17272d", weight="bold", size=10)
        ax.tick_params(axis="both", length=0, colors="#44565e", labelsize=9)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
        ax.xaxis.set_major_locator(plt.MaxNLocator(5))
        ax.grid(axis="x", color="#dce3e6", linewidth=.65)
        ax.set_axisbelow(True)
        for spine in ax.spines.values():
            spine.set_visible(False)
    output = ROOT / "figures" / "worktree-storage.png"
    output.parent.mkdir(exist_ok=True)
    fig.savefig(output, dpi=180, facecolor="white")
    plt.close(fig)


def render_rust():
    fixtures = [
        ("Btrfs · 16 files · 8 MiB", "rust-40-btrfs-shared-seed.json"),
        ("APFS · 16 files · 8 MiB", "rust-40-apfs.json"),
        ("APFS · 16 files · 32 MiB", "rust-40-apfs-32mib.json"),
        ("APFS · 128 files · 16 MiB", "rust-40-apfs-128-files.json"),
    ]
    fig, ax = plt.subplots(figsize=(8.5, 4.65))
    fig.subplots_adjust(left=.29, right=.95, top=.75, bottom=.19)
    fig.text(.04, .94, "Space used by 40 edited worktrees", fontsize=19, weight="bold")
    fig.text(.04, .86, "Allocated MiB, median of four paired trials per fixture", fontsize=10)
    ticks = []
    for index, (_, filename) in enumerate(fixtures):
        rows = json.loads((DATA / filename).read_text())["runs"]
        stock, anton = [
            median(row["allocated"]["final"] for row in rows if row["arm"] == arm) / 2**20
            for arm in ("git", "strata")
        ]
        y = len(fixtures) - index
        ticks.append(y)
        ax.barh(y, 100, color="#dbe2e5", height=.50)
        ax.barh(y, 100 * anton / stock, color="#00796e", height=.50)
        ax.text(17, y, f"{anton:,.1f} MiB Anton", va="center", color="#10433d", fontsize=10)
        ax.text(98, y, f"{stock:,.1f} MiB Git", va="center", ha="right",
                fontsize=10, color="#30414a")
    ax.set(yticks=ticks, yticklabels=[label for label, _ in fixtures],
           xticks=[0, 25, 50, 75, 100], xlim=(0, 100), ylim=(.5, 4.5))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}%"))
    ax.tick_params(length=0, pad=8)
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.text(.04, .035, "Btrfs counts unique data extents. APFS counts the whole private volume.",
             fontsize=9, color="#475c66")
    fig.savefig(ROOT / "figures" / "rust-worktree-storage.png", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    render()
    render_rust()
