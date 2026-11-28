"""Report pack block estimates on the pinned fixture before any timed runs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from t3_compression import NATIVE_GIT, TrialImage, native_env, prepare

TREE = "dc2bc7102cf41b0ebacbc8b0534d7baac7060d09"
fixture = Path(sys.argv[1]).resolve(strict=True)
binary = Path(sys.argv[2]).resolve(strict=True)
with tempfile.TemporaryDirectory(dir=".") as scratch:
    scratch = Path(scratch).resolve()
    source = scratch / "source"
    prepare(source, fixture)
    image = TrialImage(scratch)
    try:
        image.attach()
        root = image.mount.resolve()
        block = os.statvfs(root).f_frsize
        assert block == 4096
        repo = root / "fixture"
        subprocess.run([NATIVE_GIT, "clone", "--no-local", "-q", source, repo],
                       check=True, env=native_env(scratch))
        cache = root / "profile/caches/worktree-checkouts"
        stage = cache / "bucket/.staging-survey"
        files = stage / "files"
        files.mkdir(parents=True)
        env = native_env(scratch) | {"GIT_INDEX_FILE": str(stage / "index")}
        output = subprocess.check_output(
            [binary, cache, files, TREE, "survey", f"--git-dir={repo / '.git'}", f"--work-tree={files}"],
            env=env, text=True,
        )
        assert not any(files.iterdir())
        print(json.dumps(dict(apfs_block_bytes=block, **json.loads(output)), indent=2))
    finally:
        image.detach()
