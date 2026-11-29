"""Use the intact T3 cache when the optional compressed writer cannot load."""

import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("runtimes", "fixture", "node", "output"):
        p.add_argument("--" + key, type=Path, required=True)
    a = p.parse_args()
    runs = a.runtimes.resolve()
    source = runs / "direct"
    here = Path(__file__).resolve().parent
    bench = here.parents[1]
    # The comparison harness verifies the same T3 RPC, cache clone IDs, manifest,
    # independent user edits and absence of compression on both metadata files.
    with tempfile.TemporaryDirectory(dir=runs, prefix="declined-") as tmp:
        arm = Path(tmp)
        program = (source / "binMain.mjs").read_text()
        for old, new in (
            (runs / "direct.dylib", arm / "missing.dylib"),
            (runs / "direct.log", runs / (arm.name + ".log")),
        ):
            assert program.count(json.dumps(str(old))) == 1
            program = program.replace(json.dumps(str(old)), json.dumps(str(new)))
        (arm / "binMain.mjs").write_text(program)
        for name in ("node_modules", "client", "resource-monitor"):
            (arm / name).symlink_to(
                (source / name).resolve(strict=True), target_is_directory=True
            )
        (arm / "entry.mjs").write_bytes((source / "entry.mjs").read_bytes())
        launcher = arm / "t3"
        launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.quote(str(a.node))
            + " "
            + shlex.quote(str(arm / "entry.mjs"))
            + ' "$@"\n'
        )
        launcher.chmod(0o755)
        subprocess.run(
            [
                sys.executable,
                here / "run.py",
                "--fixture-repo",
                a.fixture,
                "--runtimes",
                runs,
                "--scratch",
                runs / "profiles",
                "--node",
                a.node,
                "--checks",
                bench / "results/checkout-macos-rc4-5413/run.py",
                "--arms",
                arm.name,
                "--blocks",
                "1",
                "--output",
                a.output,
            ],
            check=True,
        )
        (profile,) = json.loads(a.output.read_text())["profiles"]
        assert all(item["usedBulk"] for item in profile["phases"])
        assert not any(x["compressed"] for x in profile["private_metadata"].values())
        (runs / (arm.name + ".log")).unlink()


if __name__ == "__main__":
    main()
