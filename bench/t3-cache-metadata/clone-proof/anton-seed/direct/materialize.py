"""Time the alpha.4 materializer on the pinned T3 tree with and without phase timers."""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from pathlib import Path

GIT = "/opt/homebrew/bin/git"
HEAD = "81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974"
TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"
PHASES = {"pre_clone", "clonefile", "metadata", "recheck", "register_publish"}


def manifest(root, names):
    digest = hashlib.sha256()
    for name in names:
        path = root / os.fsdecode(name)
        assert path.is_file() and not path.is_symlink()
        digest.update(name + b"\0" + (path.stat().st_mode & 0o111).to_bytes(1))
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("anton", "timed", "bundle", "output"):
        p.add_argument("--" + name, type=lambda s: Path(s).resolve(), required=True)
    a = p.parse_args()
    assert platform.system() == "Darwin"
    reference = hashlib.sha256(a.anton.read_bytes()).hexdigest()
    assert (
        reference == "9df7c7412c5bd1b185e5dccf791e13247bc976107e2fd3fbbf603a1d2c05cb31"
    )
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ant-phase-") as tmp:
        base = Path(tmp)
        home, repo, trace, bindir = (
            base / name for name in ("home", "repo", "hits", "bin")
        )
        home.mkdir()
        bindir.mkdir()
        shim = bindir / "git"
        native = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env = {
            "LC_ALL": "C",
            "HOME": str(home),
            "PATH": native,
            "STRATA_HOME": str(base / "state"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "STRATA_TRACE": str(trace),
        }

        def call(*args, shimmed=False):
            return subprocess.run(
                args,
                env={**env, "PATH": str(bindir) + ":" + native} if shimmed else env,
                check=True,
                capture_output=True,
                cwd=base,
                timeout=120,
            )

        call(GIT, "clone", "-q", "-b", "main", a.bundle, repo)
        assert call(
            GIT, "-C", repo, "rev-parse", "HEAD", "HEAD^{tree}"
        ).stdout.decode().splitlines() == [HEAD, TREE]
        names = (
            call(GIT, "-C", repo, "ls-files", "-z").stdout.rstrip(b"\0").split(b"\0")
        )
        assert len(names) == 6001
        expected = manifest(repo, names)
        call(a.anton, "register", repo)
        shim.symlink_to(a.anton)
        call(
            shim,
            "-C",
            repo,
            "worktree",
            "add",
            "--detach",
            base / "first",
            "HEAD",
            shimmed=True,
        )
        try:
            call(a.anton, "warm")
            rows = []
            for i in range(12):
                arm = ("release", "timed", "timed", "release")[i % 4]
                shim.unlink()
                shim.symlink_to(a.anton if arm == "release" else a.timed)
                branch = f"trial-{i}"
                wt = base / branch
                call(GIT, "-C", repo, "branch", branch, "HEAD")
                before = trace.read_bytes() if trace.exists() else b""
                start = time.monotonic_ns()
                res = call(
                    shim, "-C", repo, "worktree", "add", wt, branch, shimmed=True
                )
                total = (time.monotonic_ns() - start) / 1e6
                assert trace.read_bytes()[len(before) :].splitlines() == [b"seed-hit"]
                fields = re.findall(
                    rb"^ANTON_PHASE (\w+) (\d+)$", res.stderr, re.MULTILINE
                )
                phases = {k.decode(): int(v) / 1e6 for k, v in fields}
                assert set(phases) == (PHASES if arm == "timed" else set())
                assert len(fields) == len(phases)
                assert manifest(wt, names) == expected
                assert (
                    call(GIT, "-C", wt, "branch", "--show-current")
                    .stdout.strip()
                    .decode()
                    == branch
                )
                assert (
                    call(GIT, "-C", wt, "rev-parse", "HEAD").stdout.strip().decode()
                    == HEAD
                )
                assert call(GIT, "-C", wt, "status", "--porcelain").stdout == b""
                rows.append(
                    {
                        "arm": arm,
                        "pair": i // 2,
                        "total_ms": total,
                        "phases_ms": phases,
                        "verified": True,
                    }
                )
                call(GIT, "-C", repo, "worktree", "remove", wt)
        finally:
            call(a.anton, "clear-seeds")
    a.output.write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "head": HEAD,
                "tree": TREE,
                "files": len(names),
                "manifest": expected,
                "release_sha256": reference,
                "timed_sha256": hashlib.sha256(a.timed.read_bytes()).hexdigest(),
                "macos": platform.mac_ver()[0],
                "rows": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
