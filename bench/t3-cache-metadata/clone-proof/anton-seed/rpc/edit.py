"""Check a restored-mtime edit immediately after T3 returns a repeat checkout."""

import os
import subprocess
import tempfile
from pathlib import Path

GIT = "/opt/homebrew/bin/git"


SAMPLE = "apps/desktop/src/app/CodexAuthCallback.test.ts"


def control(wt, env, config):
    sample = SAMPLE
    path = wt / sample
    initial = path.stat()
    before = path.read_bytes()
    try:
        with path.open("r+b") as file:
            file.write(bytes([before[0] ^ 1]))
        os.utime(path, ns=(initial.st_atime_ns, initial.st_mtime_ns))
        assert (
            path.stat().st_mtime_ns == initial.st_mtime_ns
            and path.stat().st_size == len(before)
        )
        status = [
            "--no-optional-locks",
            "status",
            "--porcelain",
            "--untracked-files=no",
        ]
        actual = subprocess.check_output([GIT, "-C", wt, *config, *status], env=env)
        # A read-tree index has no cached file statistics or monitor token.
        with tempfile.TemporaryDirectory(dir=Path(env["STRATA_HOME"]).parent) as temp:
            alternate = {**env, "GIT_INDEX_FILE": str(Path(temp) / "index")}
            args = [GIT, "-C", wt, "-c", "core.fsmonitor=false"]
            subprocess.run([*args, "read-tree", "HEAD"], env=alternate, check=True)
            expected = subprocess.check_output([*args, *config, *status], env=alternate)
        assert expected == (" M " + sample + "\n").encode()
        return {
            "config": config,
            "detected": actual == expected,
            "oracle_detected": True,
        }
    finally:
        with path.open("r+b") as file:
            file.write(before[:1])
        os.utime(path, ns=(initial.st_atime_ns, initial.st_mtime_ns))
