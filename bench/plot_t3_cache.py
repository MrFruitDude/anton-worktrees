"""Plot confirmed warm T3 creates and storage after branch divergence."""
import json
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

BENCH = Path(__file__).resolve().parent


def main():
    source = BENCH / "results" / "t3-builtin-cache-source.json"
    trials = json.loads(source.read_text())["trials"]
    arms = ["stock", "builtin", "anton"]
    timing, storage = [], []
    for arm in arms:
        rows = [t for t in trials if t["arm"] == arm]
        warm = [c for t in rows for c in t["creates"][1:4]]
        assert all(c["ref"] == "main" and c["status"] == "" for c in warm)
        if arm != "stock":
            assert all(c["cache_published_before"] for c in warm)
        timing.append(median(c["ms"] for c in warm))
        storage.append(median(t["creates"][-1]["storage"]["unique_file_data_bytes"]
                              for t in rows) / 2**20)
    fig, axes = plt.subplots(1, 2, figsize=(9, 4.0))
    fig.subplots_adjust(left=.14, right=.97, top=.70, bottom=.23, wspace=.52)
    fig.text(.025, .93, "T3 on its own server source", size=18, weight="bold")
    fig.text(.025, .84, "MacBook APFS · 1,807 tracked files · packaged nightly",
             color="#415462", size=10)
    for ax, values, title, unit in zip(axes, [timing, storage],
                                      ["Warm worktree creation", "Eight worktrees, three commits"],
                                      ["ms", "MiB"]):
        ax.set_title(title, loc="left", size=11, weight="bold")
        ax.barh([2, 1, 0], values, color=["#71808d", "#2d628b", "#00796e"], height=.52)
        for y, value in zip([2, 1, 0], values):
            ax.text(value, y, f"  {value:.0f} {unit}", va="center", size=10)
        ax.set(yticks=[2, 1, 0], yticklabels=["Stock Git", "T3 cache", "Anton RC1"],
               xlim=(0, max(values)*1.30), ylim=(-.55, 2.55), xticks=[])
        ax.tick_params(length=0, labelsize=9)
        for spine in ax.spines.values():
            spine.set_visible(False)
    fig.text(.025, .08, "Creation shows the median. Storage counts distinct regular-file data in the source,",
             color="#415462", size=9)
    fig.text(.025, .035, "checkouts and checkout caches. Git history and filesystem metadata are excluded.",
             color="#415462", size=9)
    fig.savefig(BENCH / "figures" / "t3-native-cache.png", dpi=175)
    plt.close(fig)


if __name__ == "__main__":
    main()
