"""Render the final packaged T3 experiment from its matched raw observations."""
import json
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "current"))
from chart import COLORS, INK, MUTED, PAPER, Patch, device_bytes, panel, plt, retained


def main():
    rows = json.loads((HERE / "comparison.json").read_text())["runs"]
    arms = [r["arm"] for r in rows if r["pair"] == 0]
    assert len(arms) == len(set(arms)) == 3 and arms[0] == "builtin"
    assert [r["arm"] for r in rows if r["pair"] == 1] == arms[::-1]
    metrics = [
        ("Retained APFS", retained, "MB", 1),
        ("Virtual-device reads", lambda r: device_bytes(r, "Read"), "MB", 1),
        ("Virtual-device writes", lambda r: device_bytes(r, "Write"), "MB", 1),
        ("Cache preparation CPU", lambda r: r["trace"]["build"]["stage_cpu_s"], "seconds", 2),
        ("Time until cache ready", lambda r: r["readiness_ms"], "milliseconds after first response", 0),
        ("Warm checkout RPC", lambda r: median(v["ms"] for v in r["records"][1:]), "milliseconds", 0),
    ]
    fig, axes = plt.subplots(2, 3, figsize=(12, 6.4), facecolor=PAPER)
    fig.subplots_adjust(left=0.055, right=0.95, top=0.715, bottom=0.16, hspace=0.71, wspace=0.19)
    for axis, (title, value, unit, precision) in zip(axes.flat, metrics):
        observations = [[value(r) for r in rows if r["arm"] == a] for a in arms]
        axis.set_facecolor(PAPER)
        panel(axis, title, observations, unit, precision, max(map(max, observations)) * 1.3)
    fig.text(0.055, 0.935, "Reusing compressed Git data in the T3 Mac cache",
             color=INK, fontsize=23, fontweight="bold")
    fig.text(0.055, 0.882, "T3 .5399 on Apple Silicon  •  1,615 TypeScript files  •  Four checkouts per profile",
             color=MUTED, fontsize=11)
    labels = ("Native T3", "Inline compressed files", "Inline and resource-fork files")
    fig.legend(handles=[Patch(facecolor=c, label=l) for c, l in zip(COLORS, labels)], loc="upper left",
               bbox_to_anchor=(0.055, 0.846), ncols=3, frameon=False, labelcolor=INK,
               fontsize=11, borderaxespad=0)
    fig.text(0.055, 0.064, "Bars show medians. Ticks show the two profiles in reversed trial order.",
             color=MUTED, fontsize=9.5)
    fig.text(0.055, 0.035, "Whole-volume allocation includes source, Git, checkout cache and four worktrees.",
             color=MUTED, fontsize=9.5)
    fig.savefig(HERE / "comparison.png", dpi=180, facecolor=PAPER)
    plt.close(fig)


if __name__ == "__main__":
    main()
