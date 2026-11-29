"""Measure three diagnostic T3 variants with the Git store, cache and four worktrees on APFS."""

import argparse
import importlib.util
import json
from pathlib import Path
import resource
import tempfile

import measured
from device_io import delta, flush, run
from volume import attach, capacity, counters


def cpu():
    rows = [
        resource.getrusage(who)
        for who in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
    ]
    return sum(r.ru_utime + r.ru_stime for r in rows)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for n in ("fixture-repo", "runtimes", "node", "scratch", "output", "checks"):
        p.add_argument("--" + n, type=Path, required=True)
    a = p.parse_args()
    a.path = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    a.messages, a.mixed, a.skip_browser, a.sample_mtime, a.repeats = (
        80,
        False,
        True,
        False,
        4,
    )
    a.variant, a.rust = "builtin", None
    spec = importlib.util.spec_from_file_location("checks", a.checks)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    head = measured.output("git", "-C", a.fixture_repo, "rev-parse", "HEAD")
    assert measured.manifest(a.fixture_repo) == checks.FIXTURE_MANIFEST
    out = dict(state="RUNNING", profiles=[])
    for pair, order in enumerate(
        (("native", "direct", "retained"), ("retained", "direct", "native"))
    ):
        for arm in order:
            a.t3 = a.runtimes / arm / "t3"
            audit = a.runtimes / (arm + ".log")
            offset = audit.stat().st_size if audit.exists() else 0
            with tempfile.TemporaryDirectory(dir=a.scratch) as name:
                base = Path(name).resolve()
                mount = base / "apfs"
                mount.mkdir()
                image = base / "worktrees.sparseimage"
                run(
                    "hdiutil",
                    "create",
                    "-quiet",
                    "-size",
                    "2g",
                    "-type",
                    "SPARSE",
                    "-fs",
                    "APFS",
                    image,
                )
                dev = attach(image, mount)
                attached = True
                try:
                    (mount / ".metadata_never_index").touch()
                    before = counters(dev)
                    intervals = []

                    def settle():
                        nonlocal dev, attached, before
                        flush(mount, False)
                        intervals.append(delta(before, counters(dev)))
                        run("diskutil", "eject", mount)
                        attached = False
                        dev = attach(image, mount)
                        attached = True
                        size = capacity(mount)
                        before = counters(dev)
                        return size

                    start = cpu()
                    row = measured.trial(a, mount, "builtin", settle)
                    row["whole_harness_cpu_seconds"] = cpu() - start
                    assert len(intervals) == 3
                    row["prep_io"], row["app_and_checks_io"] = intervals[1:]
                    checks.validate(row, "builtin", head)
                    row["edit_control"] = checks.check_edit(
                        "/opt/homebrew/bin/git", mount, a.path
                    )
                    (cache,) = (mount / "profile/caches/worktree-checkouts").glob(
                        "*/*/directories"
                    )
                    flags = {
                        n: bool((cache.parent / n).stat().st_flags & 32)
                        for n in ("index", "directories")
                    }
                    assert all(v == (arm != "native") for v in flags.values())
                    row["private_compressed"] = flags
                    if arm == "retained":
                        for req in row["creates"][1:]:
                            assert (
                                req["worktree_index_before_status"]["compressed"]
                                and req["worktree_index_before_status"]["mtime_ns"]
                                == 10**9
                            )
                finally:
                    if attached:
                        run("diskutil", "eject", mount)
            with audit.open("rb") as f:
                f.seek(offset)
                events = [json.loads(line) for line in f]
            assert len(events) == 3 and all(e["success"] for e in events)
            if arm != "native":
                assert all(e["usedBulk"] for e in events)
            out["profiles"].append(dict(row, arm=arm, pair=pair, events=events))
            a.output.write_text(json.dumps(out, indent=2) + "\n")
            print(pair, arm, row["whole_volume"], flush=True)
    out["state"] = "COMPLETE"
    a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
