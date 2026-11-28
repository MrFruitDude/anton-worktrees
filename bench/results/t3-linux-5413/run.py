"""Run reversed Linux packaged T3 profiles with a fixed number of repeated browser clicks."""
import argparse
import functools
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "t3-linux-5399/harness"))
import qualify


T3_SHA256 = "d71f30db86ab301b7e0c59ab5aa9c8467806b21108ca613f438167c4b091850c"
ANTON_SHA256 = "e0640194148f1cc015edb013ecfbe41273eece2e5d3cf672fbcb379967630656"
T3_VERSION = "0.1.14-nightly.20261128.5413"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("t3", "anton", "scratch", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--warm-rounds", choices=(24, 36), type=int, default=36)
    args = parser.parse_args()
    t3, anton, scratch = (
        path.resolve(strict=True) for path in (args.t3, args.anton, args.scratch)
    )
    output = qualify.output
    assert platform.machine() == "x86_64"
    assert output("findmnt", "-T", scratch, "-no", "FSTYPE") == "btrfs"
    assert qualify.sha(t3) == T3_SHA256 and qualify.sha(anton) == ANTON_SHA256
    assert output(t3, "--version") == f"t3 v{T3_VERSION}"
    assert output(anton, "--version") == "strata-worktrees 0.2.0-rc.4"
    record = dict(
        status="RUNNING", filesystem="Btrfs", architecture=platform.machine(),
        kernel=platform.release(), logical_cpus=os.cpu_count(),
        git=output("/usr/bin/git", "--version"), node=output("/usr/bin/node", "--version"),
        chromium=output("/usr/bin/chromium", "--version"),
        chromedriver=output("/usr/bin/chromedriver", "--version").split(" (")[0],
        t3_version=T3_VERSION, anton_version="0.2.0-rc.4",
        t3_sha256=T3_SHA256, anton_sha256=ANTON_SHA256,
        orders=[["stock", "rc4"], ["rc4", "stock"]], warm_rounds=args.warm_rounds, profiles=[],
    )

    def checkpoint():
        temp = args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(record, indent=2) + "\n")
        temp.replace(args.output)

    browser = functools.partial(qualify.browser, rounds=args.warm_rounds)

    def repeated_browser(browser_args, root, env, url, token, _historical_rounds):
        return browser(browser_args, root, env, url, token)

    checkpoint()
    # Override the repeat count for this run only. The historical harness retains four repeats.
    with patch.object(qualify, "browser", repeated_browser):
        for block, order in enumerate(record["orders"], start=1):
            for position, route in enumerate(order, start=1):
                with tempfile.TemporaryDirectory(prefix=f"{block}-{route}-", dir=scratch) as folder:
                    load_before = os.getloadavg()
                    row = qualify.trial(Path(folder), t3, anton if route == "rc4" else None)
                    row.update(block=block, position=position, route=route,
                               load_before=load_before, load_after=os.getloadavg())
                    assert row["server_version"] == T3_VERSION
                    assert row["capability_present"] is False
                    assert row["thread_open"]["cold_route_count"] == 4
                    assert row["thread_open"]["warm_route_count"] == args.warm_rounds
                    record["profiles"].append(row)
                    checkpoint()
                    print(f"Block {block}, {route}: 4 first opens, {args.warm_rounds} revisits", flush=True)
    record["status"] = "COMPLETE"
    checkpoint()


if __name__ == "__main__":
    main()
