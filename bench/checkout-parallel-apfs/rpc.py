"""Compare four paths in the same unmodified T3 .5413 nightly, in reversed order."""

import argparse
import importlib.util
import json
import os
import tempfile
from pathlib import Path
import t3_builtin_cache as bench


def run(a):
    spec = importlib.util.spec_from_file_location("rc4_checks", a.checks)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    assert bench.sha(a.t3) == checks.SHA256["t3"]
    git = "/opt/homebrew/bin/git"
    assert (
        bench.output(git, "-C", a.fixture_repo, "rev-parse", "HEAD^{tree}")
        == checks.FIXTURE_TREE
    )
    assert bench.manifest(a.fixture_repo) == checks.FIXTURE_MANIFEST
    head = bench.output(git, "-C", a.fixture_repo, "rev-parse", "HEAD")
    a.path = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    a.mixed, a.skip_browser, a.sample_mtime, a.repeats = False, True, False, 4
    arms = ("stock", "baseline", "candidate", "builtin")
    result = dict(
        status="RUNNING",
        t3_sha256=bench.sha(a.t3),
        fixture_tree=checks.FIXTURE_TREE,
        git=bench.output(git, "--version"),
        macos=bench.output("/usr/bin/sw_vers", "-productVersion"),
        binaries={arm: bench.sha(getattr(a, arm)) for arm in ("baseline", "candidate")},
        trials=[],
    )
    for seq in (arms, arms[::-1]):
        for arm in seq:
            route = "anton" if arm in ("baseline", "candidate") else arm
            a.rust = a.candidate if arm == "candidate" else a.baseline
            with tempfile.TemporaryDirectory(dir=a.scratch) as folder:
                load = os.getloadavg()
                row = bench.trial(a, Path(folder), route, None)
                checks.validate(row, route, head)
                row["edit_control"] = checks.check_edit(git, Path(folder), a.path)
                row.update(variant=arm, load_start=load, load_end=os.getloadavg())
            result["trials"].append(row)
            a.output.write_text(json.dumps(result, indent=2) + "\n")
            print(arm, "verified", len(row["creates"]), flush=True)
    result["status"] = "COMPLETE"
    a.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in (
        "t3",
        "checks",
        "scratch",
        "fixture-repo",
        "candidate",
        "baseline",
        "output",
        "node",
    ):
        p.add_argument("--" + name, required=True, type=Path)
    run(p.parse_args())
