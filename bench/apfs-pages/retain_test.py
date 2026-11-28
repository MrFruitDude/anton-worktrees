"""Four retained bundles, then derive a fifth from the oldest. Uses a disposable image."""

import json
import os
import sys
import tempfile
from pathlib import Path
from bench import GIT, Image, compare, git, manifest, require, run
from pages import clean_env


def main(binary, output):
    require(not output.exists(), "output exists")
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as d:
        base = Path(d).resolve()
        image = Image(base)
        image.attach()
        try:
            cache, repo = image.mount / "cache", image.mount / "repo"
            home = base / "home"
            home.mkdir()
            repo.mkdir()
            env = dict(clean_env(home), QUALIFY_NATIVE_TIMES="1")
            git(repo, "init", "-q", "-b", "main", env=env)
            ids = []
            ordered = []
            for i in range(5):
                (repo / "payload").write_text(str(i))
                git(repo, "add", ".", env=env)
                git(repo, "commit", "-qm", str(i), env=env)
                rev = git(repo, "rev-parse", "HEAD", env=env).decode().strip()
                ids.append(rev)
                args = dict(env, QUALIFY_BASE_COMMIT=ids[0])
                run(
                    binary,
                    "adjacent" if i == 4 else "exact",
                    GIT,
                    repo,
                    cache,
                    rev,
                    env=args,
                )
                bundles = set(cache.glob("rust-v1/*/*/tree"))
                [fresh] = bundles - set(ordered)
                ordered.append(fresh)
                if i == 0:
                    saved = manifest(fresh.parent, pristine=True)
            compare(
                manifest(ordered[0].parent, pristine=True),
                saved,
                "oldest donor during eviction",
            )
            require(
                len(bundles) == 4
                and ordered[1] not in bundles
                and ordered[0] in bundles,
                "wrong eviction",
            )
            require((ordered[-1] / "payload").read_text() == "4", "bad derived content")
            output.write_text(
                json.dumps(
                    dict(
                        seeds_before=4,
                        seeds_after=len(bundles),
                        donor="oldest",
                        donor_bundle_and_full_metadata="unchanged",
                        eviction="oldest other",
                        target="verified",
                    ),
                    indent=2,
                )
                + "\n"
            )
        finally:
            image.detach()


if __name__ == "__main__":
    os.umask(0o022)
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
