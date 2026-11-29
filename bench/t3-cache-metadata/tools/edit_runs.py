"""Use the same warm checkout to compare default Git with an independent index."""

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

import edit_base
from device_io import apfs


def main():
    p = argparse.ArgumentParser()
    for name in ("runtimes", "fixture", "scratch", "node", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--arms", nargs="+", default=["control", "bulk", "guarded"])
    p.add_argument("--blocks", type=int, default=2)
    a = p.parse_args()
    output = {"state": "RUNNING", "profiles": []}
    for block in range(a.blocks):
        for arm in a.arms if block % 2 == 0 else reversed(a.arms):
            rows = []
            options = SimpleNamespace(
                t3=a.runtimes / arm / "t3", fixture=a.fixture, node=a.node, anton=None
            )
            with tempfile.TemporaryDirectory(dir=a.scratch) as f:
                base = Path(f).resolve()
                with apfs(base, owners=True) as (mount, _, _):
                    edit_base.run_profile(options, mount, base, rows, 1)
            assert len(rows) == 6 and all(
                x["cache_hit"] and x["peers_unchanged"] and x["restored_clean"]
                for x in rows
            )
            output["profiles"].append(
                dict(
                    arm=arm,
                    block=block,
                    source_sha256=hashlib.sha256(
                        (a.runtimes / arm / "binMain.mjs").read_bytes()
                    ).hexdigest(),
                    rows=rows,
                )
            )
            a.output.write_text(json.dumps(output, indent=2) + "\n")
            print("complete", block, arm, flush=True)
    output["state"] = "COMPLETE"
    a.output.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
