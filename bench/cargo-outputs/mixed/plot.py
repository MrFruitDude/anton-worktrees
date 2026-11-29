"""Show the retained allocation for each matched Btrfs guest."""
import json
from pathlib import Path

import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent

def retained(run):
    volume = run["allocation"]
    return (sum(volume["retained"].values()) - sum(volume["empty"].values())) / 1_000_000

def main():
    fig, ax = plt.subplots(figsize=(8.3,3.6))
    for i,name in enumerate(("result.json","reverse-result.json")):
        data = json.loads((ROOT/name).read_text())
        assert data["state"] == "COMPLETE"
        for bar,run in enumerate(data["runs"]):
            y = 3-i*2-bar*0.67
            value = retained(run)
            stock = run["arm"] == "stock"
            ax.barh(y, value, height=0.46,color="#597489" if stock else "#176f5d")
            ax.text(value+10,y,f"{value:.1f} MB",va="center")
    ax.set_xlim(0,1080)
    ax.set_yticks([3,2.33,1,0.33], ["Stock Git", "Anton alpha.5", "Anton alpha.5", "Stock Git"])
    ax.set_xticks([])
    ax.tick_params(axis="y",length=0)
    ax.spines[:].set_visible(False)
    fig.suptitle("Disk space for the Rust outputs from 12 actual worktrees",x=.04,ha="left",fontweight="bold")
    fig.text(.04,.85,"1,480 files, two reversed pairs. Complete Btrfs allocation above an empty volume.")
    fig.text(.04,.035,"Default zstd level 3 on both volumes. Each worktree has independent, writable files.",fontsize=9)
    fig.tight_layout(rect=(.018,.09,.99,.80))
    fig.savefig(ROOT/"retained.png",bbox_inches="tight",dpi=165)
    plt.close(fig)

if __name__ == "__main__":
    main()
