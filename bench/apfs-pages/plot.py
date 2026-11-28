"""Plot measured physical storage for the two changed files, including cache copies."""
import json
from pathlib import Path
from statistics import mean

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parent


def read(name):
    return json.loads((ROOT / name).read_bytes())


def main():
    rust = read("pages-isolated.json")
    t3 = [read(f"t3-isolated{i}.json") for i in (1, 2)]
    results = {"T3 built-in cache": [], "Anton, whole changed files": [], "Anton, changed pages": []}
    for row in t3:
        assert row["revisions"] == rust["revisions"] and row["verified_worktrees"] == 12
        results["T3 built-in cache"].append(row["two_files_unique_physical_bytes"])
    for arm in rust["arms"]:
        label = {"adjacent": "Anton, whole changed files", "pages": "Anton, changed pages"}[arm["mode"]]
        assert sum(check["dirty"] for check in arm["checks"]) == 12
        results[label].append(arm["io"]["two_files_unique_physical_bytes"])
    assert all(len(samples) == 2 for samples in results.values())
    values = [mean(sum(sample.values()) for sample in samples) / 2**20 for samples in results.values()]
    fig, ax = plt.subplots(figsize=(8, 3.35))
    fig.subplots_adjust(left=.295, right=.965, top=.71, bottom=.22)
    fig.text(.026, .89, "Disk space for a changing lockfile and texture", size=17, weight="bold")
    fig.text(.026, .79, "Four commits, twelve edited worktrees, two runs per method on APFS", size=10)
    ys = [2, 1, 0]
    ax.barh(ys, values, color=["#334d6b", "#7e918c", "#08775c"], height=.50)
    ax.set(yticks=ys, yticklabels=list(results), xlim=(0, max(values) * 1.23), xticks=[])
    for y, value in zip(ys, values):
        ax.text(value, y, f"  {value:.1f} MiB", va="center", size=10)
    ax.tick_params(length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.text(.026, .08, "Counts each physical block once across source, worktrees and caches.", size=9)
    fig.text(.026, .027, "The Anton methods are prototypes. Whole-volume and timing results are in the report.", size=9)
    fig.savefig(ROOT / "changed-files.png", dpi=170)
    plt.close(fig)

    holdout = read("holdout/raw.json")
    assert holdout["status"] == "COMPLETE"
    groups = [[r for r in holdout["trials"] if r["arm"] == name] for name in ("builtin", "page")]
    assert all(len(g) == 2 for g in groups)
    def retained(run):
        return (run["capacity"]["after_edits"] - run["capacity"]["empty"]) / 2**20
    def written(run):
        return run["create_prepare_status_io"]["Bytes (Write)"] / 2**20
    fig, axes = plt.subplots(1, 2, figsize=(8.35, 3.2))
    fig.subplots_adjust(left=.145, right=.97, top=.68, bottom=.27, wspace=.54)
    fig.text(.025, .90, "Cold first checkout on every new revision", size=17, weight="bold")
    fig.text(.025, .79, "Packaged T3 on APFS, four revisions, twelve worktrees, two reversed pairs", size=10)
    for ax, calculate, title in zip(axes, [retained, written], ["Retained after edits", "Device writes during setup"]):
        values = [mean(calculate(run) for run in group) for group in groups]
        ax.set_title(title, loc="left", weight="bold", size=10)
        ax.barh([1, 0], values, color=["#334d6b", "#08775c"], height=.5)
        ax.set(yticks=[1, 0], yticklabels=["T3 cache", "Prototype"], xticks=[], xlim=(0, max(values) * 1.43))
        for y, value in zip([1, 0], values):
            ax.text(value, y, f"  {value:.1f} MiB", va="center", size=9)
        ax.tick_params(length=0)
        for spine in ax.spines.values():
            spine.set_visible(False)
    fig.text(.025, .12, "Both arms include the same T3 profile, checkout caches, Git data and filesystem metadata.", size=9)
    fig.text(.025, .045, "Writes cover creation, preparation and first status on each private disk image.", size=9)
    fig.savefig(ROOT / "holdout/whole-volume.png", dpi=170)
    plt.close(fig)


if __name__ == "__main__":
    main()
