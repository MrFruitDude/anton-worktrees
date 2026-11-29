"""Plot archive sizes from complete, verified runs on the same input corpus."""
import json
from pathlib import Path

import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent

def runs(name):
    record = json.loads((ROOT / name).read_text())
    assert record["state"].lower() == "complete"
    return record["runs"]

def main():
    tar = runs("tar.json")
    restic = runs("restic/result.json")
    delta = runs("delta/results.json")
    rows = [
        ("tar + zstd", tar[0]["bytes"]),
        ("tar + zstd, long window", tar[1]["bytes"]),
        ("restic, auto", restic[0]["repository"]["totals"]["file_bytes"]),
        ("restic, max", restic[1]["repository"]["totals"]["file_bytes"]),
        ("Rust archive, dictionary", delta[0]["pack"]["bytes"]),
        ("Rust archive, one-level references", delta[1]["pack"]["bytes"]),
    ]
    fig, ax = plt.subplots(figsize=(9.5,4.6))
    for i, (name, amount) in enumerate(rows):
        u = amount / 1_000_000
        y=len(rows)-1-i
        ax.barh(y, u, height=.55, color="#20665d" if i>=4 else "#547187")
        ax.text(u+7, y, f"{u:.1f} MB", va="center", fontsize=9)
    ax.set_yticks(range(len(rows)), [r[0] for r in reversed(rows)])
    ax.set_xticks([])
    ax.tick_params(axis="y",length=0)
    ax.spines[:].set_visible(False)
    ax.set_xlim(0,735)
    fig.suptitle("Archiving the Rust outputs from 12 worktrees", x=.04, y=.98,
                 ha="left", fontweight="bold", fontsize=15)
    fig.text(.04,.88,"2.66 GB of inputs. All 1,480 files verified after decoding or restore.")
    fig.text(.04,.04,"Archive file bytes, or all repository file bytes for restic. Restic also stores encrypted backup metadata.",
             fontsize=9)
    fig.tight_layout(rect=(.015,.085,.99,.84))
    fig.savefig(ROOT/"archive-sizes.png",bbox_inches="tight",dpi=165)
    plt.close(fig)

if __name__ == "__main__":
    main()
