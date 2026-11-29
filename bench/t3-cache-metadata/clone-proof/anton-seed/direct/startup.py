"""Isolate released Anton process startup from worktree creation on macOS."""

import argparse
import hashlib
import json
import os
import platform
import random
import subprocess
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("anton", "output"):
        parser.add_argument(
            "--" + name, type=lambda s: Path(s).resolve(), required=True
        )
    args = parser.parse_args()
    assert platform.system() == "Darwin"
    digest = hashlib.sha256(args.anton.read_bytes()).hexdigest()
    assert digest == "9df7c7412c5bd1b185e5dccf791e13247bc976107e2fd3fbbf603a1d2c05cb31"
    binary = Path("/opt/homebrew/bin/git")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as temp:
        root = Path(temp)
        shim = root / "git"
        shim.symlink_to(args.anton)
        env = {
            **os.environ,
            "HOME": str(root),
            "STRATA_HOME": str(root / "state"),
            "PATH": f"{root}:/opt/homebrew/bin:/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }
        commands = {
            "true": ["/usr/bin/true"],
            "dispatch_true": [args.anton, "dispatch", "/usr/bin/true"],
            "anton_version": [args.anton, "--version"],
            "git_version": [binary, "--version"],
            "shim_git_version": [shim, "--version"],
        }
        order = list(commands)
        rng = random.Random(731)
        blocks = []
        for block in range(55):
            if block % len(order) == 0:
                rng.shuffle(order)
            rotation = block % len(order)
            rows = {}
            for name in order[rotation:] + order[:rotation]:
                start = time.monotonic_ns()
                result = subprocess.run(
                    commands[name], env=env, cwd=root, capture_output=True, check=True
                )
                rows[name] = (time.monotonic_ns() - start) / 1e6
                if name in ("git_version", "shim_git_version"):
                    assert result.stdout.startswith(b"git version ")
                elif name == "anton_version":
                    assert result.stdout.startswith(b"strata-worktrees ")
                else:
                    assert not result.stdout
            blocks.append(rows)
        assert not (root / "state").exists()
    args.output.write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "macos": platform.mac_ver()[0],
                "anton_sha256": digest,
                "warmup_blocks": 5,
                "timed_blocks": 50,
                "blocks_ms": blocks,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
