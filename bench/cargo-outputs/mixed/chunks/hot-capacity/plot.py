"""Render matched retained storage and first-link results from separate Linux trials."""
import json
from pathlib import Path
from statistics import median
from matplotlib import pyplot as plt

here = Path(__file__).resolve().parent
capacity = json.loads((here / "linux-result.json").read_text())
compile_runs = json.loads((here.parent / "compiler-reads/linux-result.json").read_text())
stock = json.loads((here.parent / "recorded-resizes/v3-result.json").read_text())
assert capacity["state"] == compile_runs["state"] == stock["state"] == "complete"
assert capacity["selected"]["sha256"] == compile_runs["selected_artifact"]["sha256"]
arms = [arm for group in compile_runs["triplets"] for arm in group["arms"]]
demand = [arm["builds"][0]["wall_ms"] for arm in arms if arm["arm"] == "mounted"]
native = [arm for arm in arms if arm["arm"] == "native-hot"]
first = [arm["builds"][0]["wall_ms"] for arm in native]
all_in = [arm["native_hot_materialization"]["copy_and_metadata_ms"] + arm["builds"][0]["wall_ms"]
          for arm in native]
assert len(demand) == len(first) == 6
threshold = stock["arms"]["native"]["capacity"]["physical_used_bytes"] / 10_000_000
groups = ["unpromoted_mounted", "one_native_mounted", "four_native_copies_mounted", "four_native_reflinks"]
space = [capacity["kernel_mounted"][key]["physical_used_bytes"] / 1_000_000 for key in groups]

fig, (ax, bx) = plt.subplots(2, 1, figsize=(8.6, 6.1))
fig.subplots_adjust(left=.30, right=.92, top=.83, bottom=.12, hspace=.73)
fig.suptitle("Keeping a frequently used Rust library native", x=.045, y=.98, ha="left",
             fontsize=18, fontweight="bold", color="#172F36")
fig.text(.045, .91, "One 15.78 MB library appeared in four of the twelve worktrees.", fontsize=11)
def bars(panel, values, labels, colors, limit, units):
    marks = panel.barh(labels, values, height=.59, color=colors)
    for bar, value in zip(marks, values):
        panel.text(value - 1.4, bar.get_y() + bar.get_height() / 2, f"{value:.2f} {units}",
                   ha="right", va="center", fontsize=10, color="white", fontweight="bold")
    panel.invert_yaxis()
    panel.set_xlim(0, limit)
    panel.tick_params(axis="y", length=0, pad=8)
    panel.spines[["left", "right", "top"]].set_visible(False)
    panel.spines["bottom"].set_color("#B9C5C8")
    panel.tick_params(axis="x", colors="#516266", labelsize=8)
bars(ax, space, ["Archive only", "One native copy", "Four native copies", "Four reflinked copies"],
     ["#7A9297", "#51767F", "#84939B", "#097663"], 116, "MB")
ax.set_title("Occupied Btrfs storage", loc="left", fontsize=12, fontweight="bold")
ax.axvline(threshold, color="#98451B", lw=1.3, ls="--", zorder=0)
ax.text(threshold, 1.07, "10× target¹", transform=ax.get_xaxis_transform(),
        color="#98451B", fontsize=9, ha="center")
bars(bx, [median(demand),median(first),median(all_in)], ["Read from archive", "Native copy ready", "Copy, then compile"],
     ["#7A9297", "#097663", "#51767F"], 94, "ms")
bx.set_title("First Rust compile and link, six trials per arm", loc="left", fontsize=12, fontweight="bold")
fig.text(.045, .025, "¹ One tenth of the earlier 848.6 MB native replay. Timing uses a separate ext4 run. Mount setup is excluded.",
         color="#526268", fontsize=8)
fig.savefig(here / "hot-library.png", dpi=170)
