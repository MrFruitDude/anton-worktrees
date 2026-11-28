"""Alternating direct warm CPU trials, same repository and same four object IDs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench import GIT, Image, fixture, git, manifest, compare, require, run, timed
from pages import change, clean_env


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("original", type=Path)
    p.add_argument("buffered", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    require(not a.output.exists(), "output exists")
    os.umask(0o022)
    bins = {"original": a.original.resolve(), "buffered": a.buffered.resolve()}
    out = dict(
        binaries={
            k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in bins.items()
        },
        arms=[],
    )
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="stream-cpu-") as d:
        base = Path(d).resolve()
        img = Image(base)
        img.attach()
        try:
            home = base / "home"
            home.mkdir()
            env = dict(clean_env(home), QUALIFY_NATIVE_TIMES="1", QUALIFY_STREAM="1")
            origin = base / "origin"
            revs = fixture(origin, env, change)
            out["revisions"] = revs
            repo = img.mount / "repo"
            run(GIT, "clone", "-q", "--no-local", origin, repo, env=env)
            expected = []
            for i, rev in enumerate(revs):
                wt = img.mount / f"native-{i}"
                git(repo, "worktree", "add", "--detach", wt, rev, env=env)
                expected.append(manifest(wt))
            for i, mode in enumerate(["original", "buffered", "buffered", "original"]):
                print("Warm CPU", i + 1, mode, flush=True)
                cache = img.mount / f"cache-{i}"
                seeds = set()
                row = dict(mode=mode, warm=[])
                for j, rev in enumerate(revs):
                    warm_env = dict(env)
                    if j:
                        warm_env["QUALIFY_BASE_COMMIT"] = revs[j - 1]
                    sample = timed(
                        bins[mode],
                        "adjacent" if j else "exact",
                        GIT,
                        repo,
                        cache,
                        rev,
                        env=warm_env,
                    )
                    require(
                        not j
                        or sample["output"]
                        == "streamed_files=2 blob_bytes=10436691 page_bytes=20480",
                        "stream hit missing",
                    )
                    current = set(cache.glob("rust-v1/*/*/tree"))
                    [new] = current - seeds
                    compare(
                        manifest(new, seed=True),
                        expected[j],
                        "native seed content/metadata",
                    )
                    seeds = current
                    row["warm"].append(sample)
                out["arms"].append(row)
                a.output.write_text(json.dumps(out, indent=2) + "\n")
        finally:
            img.detach()


if __name__ == "__main__":
    main()
