"""Compare native T3 cache hits using one authenticated WebSocket for each profile."""

import argparse
import importlib.util
import json
from pathlib import Path
import resource
import tempfile
from urllib.parse import urlparse

import measured


def main():
    p = argparse.ArgumentParser()
    for n in ("fixture-repo", "scratch", "runtimes", "checks", "output", "node"):
        p.add_argument("--" + n, type=Path, required=True)
    p.add_argument("--blocks", type=int, default=4)
    p.add_argument("--arms", nargs="+", default=["control", "overlap"])
    p.add_argument("--chromium")
    p.add_argument("--chromedriver")
    p.add_argument("--rounds", type=int, default=16)
    p.add_argument(
        "--capture",
        type=Path,
        help="copy the first private cache metadata for isolated replay",
    )
    a = p.parse_args()
    spec = importlib.util.spec_from_file_location("checks", a.checks)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    assert measured.manifest(a.fixture_repo) == checks.FIXTURE_MANIFEST
    a.path = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    a.messages, a.mixed, a.skip_browser, a.sample_mtime, a.repeats = (
        80,
        False,
        not a.chromium,
        False,
        4,
    )
    a.variant, a.rust = "builtin", None
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(1024, soft), hard))
    head = measured.output("git", "-C", a.fixture_repo, "rev-parse", "HEAD")
    result = dict(
        state="RUNNING",
        fixture=checks.FIXTURE_TREE,
        arms=a.arms,
        profiles=[],
        source={arm: measured.sha(a.runtimes / arm / "binMain.mjs") for arm in a.arms},
    )
    for block in range(a.blocks):
        for arm in a.arms if block % 2 == 0 else a.arms[::-1]:
            a.t3 = a.runtimes / arm / "t3"
            audit = a.runtimes / (arm + ".log")
            offset = audit.stat().st_size if audit.exists() else 0
            with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
                root = Path(tmp).resolve()
                row = measured.trial(a, root, "builtin", None)
                checks.validate(row, "builtin", head)
                for req in row["creates"][1:]:
                    before = req["worktree_index_before_status"]
                    if arm == "retained":
                        assert before["compressed"] and before["mtime_ns"] == 10**9, (
                            before
                        )
                row["edit_control"] = checks.check_edit(
                    "/opt/homebrew/bin/git", root, a.path
                )
                (cache_files,) = (root / "profile/caches/worktree-checkouts").glob(
                    "*/*/directories"
                )
                if a.capture and not a.capture.exists():
                    import shutil

                    a.capture.mkdir()
                    for n in ("index", "directories"):
                        shutil.copyfile(cache_files.parent / n, a.capture / n)
                row["private_metadata"] = {
                    name: {
                        "length": (cache_files.parent / name).stat().st_size,
                        "compressed": bool(
                            (cache_files.parent / name).stat().st_flags & 0x20
                        ),
                    }
                    for name in ("index", "directories")
                }
                assert all(
                    meta["compressed"] == (arm in ("packed", "direct", "retained"))
                    for meta in row["private_metadata"].values()
                )
                assert not list(root.rglob(".staging-anton-*"))
            with audit.open("rb") as f:
                f.seek(offset)
                events = [json.loads(line) for line in f]
            assert len(events) == 3 and all(e["success"] for e in events), events
            if arm in (
                "bulk",
                "both",
                "checked",
                "memo",
                "packed",
                "guarded",
                "direct",
                "retained",
            ):
                assert all(e.get("usedBulk") for e in events), events
            if arm in ("overlap", "both"):
                assert all(e.get("usedStage") for e in events), events
            for click in row["cold"] + row["warm"]:
                click["route"] = urlparse(click.pop("href")).path
            row.update(arm=arm, block=block, phases=events)
            result["profiles"].append(row)
            tmp = a.output.with_suffix(".tmp")
            tmp.write_text(json.dumps(result, indent=2) + "\n")
            tmp.replace(a.output)
            print(block, arm, [round(r["ms"]) for r in row["creates"]], flush=True)
    result["state"] = "COMPLETE"
    a.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
