"""Render measured T3 browser navigation times from the recorded trials."""
import json
import math
from pathlib import Path
from statistics import median

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

RESULTS = Path(__file__).resolve().parent / "results"


def render():
    fig, axes = plt.subplots(2, 2, figsize=(8.4, 4.8), layout="constrained")
    fig.suptitle("Opening an existing thread in T3", fontsize=17, fontweight="bold")
    for column, (host, label) in enumerate((("linux", "Linux · Btrfs"), ("macbook", "macOS · APFS"))):
        report = json.loads((RESULTS / f"thread-open-{host}-rust.json").read_text())
        first, warm = axes[:, column]
        first.set_title(f"{label}\nFirst open in each of two trials", fontsize=11)
        warm.set_title("80 warm opens per configuration", fontsize=11)
        for arm, y, color in (("stock", 1, "#626e7c"), ("rust", 0, "#00776d")):
            trials = [trial for trial in report["trials"] if trial["arm"] == arm]
            cold = sorted(trial["warmup"][0]["ms"] for trial in trials)
            for offset, value in zip((-.06, .06), cold):
                first.plot(value, y+offset, "o", color=color, markersize=6)
            values = sorted(row["ms"] for trial in trials for row in trial["samples"])
            p50 = median(values)
            p95 = values[math.ceil(len(values) * .95) - 1]
            warm.hlines(y, p50, p95, color=color, lw=2)
            warm.plot(p50, y, "o", color=color)
            warm.plot(p95, y, "|", color=color, markersize=12)
            warm.annotate(f"{p50:.1f} / {p95:.1f}", (p95, y), (5, 0),
                          textcoords="offset points", va="center", fontsize=9)
        for ax, right in [(first, 1060), (warm, 180)]:
            ax.set(ylim=(-.55, 1.55), xlim=(0,right), yticks=[0,1],
                   yticklabels=["Anton", "Stock Git"], xlabel="Milliseconds")
            ax.grid(axis="x", color="#dce3e6", lw=.65)
            ax.set_axisbelow(True)
            ax.tick_params(length=0, labelsize=9)
            for spine in ax.spines.values():
                spine.set_visible(False)
    fig.supxlabel("Warm opens show median / p95. First opens use fresh browser profiles.", fontsize=9)
    fig.savefig(RESULTS / "thread-open-comparison-rust.png", dpi=160, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    render()
