"""Two paired runs of the in-memory raw blob path vs the verified Git-placed oracle."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bench
from bench import GIT, fixture, require, run
from pages import Probe, change, clean_env


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    binary = a.binary.resolve()
    require(not a.output.exists(), "output exists")
    os.umask(0o022)
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="stream-") as d:
        base = Path(d).resolve()
        home = base / "home"
        home.mkdir()
        env = clean_env(home)
        origin = base / "origin"
        revs = fixture(origin, env, change)
        out = dict(
            revisions=revs,
            git=run(GIT, "--version").decode().strip(),
            os=platform.platform(),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            arms=[],
        )
        for i, modes in enumerate([["oracle", "stream"], ["stream", "oracle"]]):
            for mode in modes:
                print(f"Pair {i + 1} {mode}", flush=True)
                with tempfile.TemporaryDirectory(dir=base) as folder:
                    arm = Path(folder) / "arm"
                    image = arm / "mount"
                    probe = Probe()
                    original = bench.timed

                    def timed(*args, env):
                        before = probe.counters(image)
                        row = original(*args, env=env)
                        row["isolated_device"] = probe.delta(
                            before, probe.counters(image)
                        )
                        return row

                    env_mode = dict(env)
                    if mode == "stream":
                        env_mode["QUALIFY_STREAM"] = "1"
                    with patch.object(bench, "timed", timed):
                        row = bench.arm(
                            arm,
                            origin,
                            revs,
                            "adjacent" if mode == "stream" else "pages",
                            binary,
                            env_mode,
                            False,
                            io_probe=probe,
                        )
                    for transition in row["warm"][1:]:
                        expected = (
                            "streamed_files=2 blob_bytes=10436691 page_bytes=20480"
                            if mode == "stream"
                            else "page_files=2 git_oracle_bytes=10436691 page_bytes=20480 runs=4"
                        )
                        require(
                            transition["output"] == expected,
                            f"wrong build path: {transition}",
                        )
                    row.update(pair=i + 1, mode=mode)
                    out["arms"].append(row)
                    a.output.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
