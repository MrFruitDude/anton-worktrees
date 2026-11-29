"""Render comparable ext4 allocation from the capacity qualification."""
import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import Patch

HERE = Path(__file__).resolve().parent
MIB = 1 << 20


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "linux-result.json")
    parser.add_argument("--output", type=Path, default=HERE / "capacity.png")
    args = parser.parse_args()
    run = json.loads(args.input.read_text())
    assert run["state"] == "complete" and run["filesystem"] == "ext4"
    native, retained, current = (run[key]["allocated_bytes"] / MIB for key in (
        "stock_native", "all_retained_mounted", "current_only_mounted"))
    history = retained - current

    ink, muted, gray, blue, orange = "#142137", "#465671", "#536786", "#1765c1", "#d7713d"
    fig, ax = plt.subplots(figsize=(10, 4.3), dpi=160)
    fig.patch.set_facecolor("#ffffff")
    ax.barh(2, native, height=.47, color=gray)
    ax.barh(1, current, height=.47, color=blue)
    ax.barh(1, history, left=current, height=.47, color=orange)
    ax.barh(0, current, height=.47, color=blue)

    for value, y in ((native, 2), (retained, 1), (current, 0)):
        ax.text(value+1, y, f"{value:.2f} MiB", va="center", fontsize=12,
                fontweight="bold", color=ink)
    ax.text(current + history/2, 1, f"{history:.2f} MiB retained for rollback",
            ha="center", va="center", fontsize=9.3, fontweight="bold", color=ink)
    ax.set_yticks([2, 1, 0], ["Native target files", "Managed · all retained", "Managed · current only"])
    ax.set_xlim(0, 69)
    ax.set_ylim(-.43, 2.46)
    ax.set_xticks([0, 10, 20, 30, 40, 50, 60])
    ax.tick_params(axis="both", colors=muted, labelsize=10.5, length=0, pad=8)
    ax.set_axisbelow(True)
    ax.grid(axis="x", color="#e4ebf3", linewidth=.85)
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.subplots_adjust(left=.245, right=.955, top=.72, bottom=.31)
    fig.text(.055,.9,"Ext4 allocation after two closes",fontsize=21,
             color=ink,fontweight="bold")
    fig.text(.056,.822,"Four target paths containing the same 15.8 MB Rust library",
             fontsize=11,color=muted)
    ax.legend(handles=[Patch(facecolor=gray,label="Native files"),
                       Patch(facecolor=blue,label="Current managed footprint"),
                       Patch(facecolor=orange,label="Additional rollback footprint")],
              frameon=False, loc="lower left", bbox_to_anchor=(-.23,-.42), ncol=3, fontsize=9.5)
    fig.text(.055,.07, "Includes file and directory blocks, archive, metadata, sidecars, receipts, workdirs and retained uppers.\n"
             "Excludes source staging, Git metadata, and memory. Both managed footprints were measured while mounted.",
             fontsize=8.5,color=muted,linespacing=1.5)
    fig.savefig(args.output,facecolor=fig.get_facecolor())
    plt.close(fig)


if __name__=="__main__":
    main()
