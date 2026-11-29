"""Compare parent-relative and absolute APFS metadata updates with native Git."""

import argparse
import hashlib
import itertools
import json
import platform
import re
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from materialize import GIT, HEAD, PHASES, TREE, manifest


def timed(command, env, cwd):
    start_cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic_ns()
    result = subprocess.run(
        command, env=env, cwd=cwd, capture_output=True, check=True, timeout=120
    )
    wall_ms = (time.monotonic_ns() - start) / 1e6
    end_cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    return result, {
        "wall_ms": wall_ms,
        "user_ms": (end_cpu.ru_utime - start_cpu.ru_utime) * 1000,
        "system_ms": (end_cpu.ru_stime - start_cpu.ru_stime) * 1000,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("absolute", "relative", "bundle", "output"):
        parser.add_argument(
            "--" + name, type=lambda p: Path(p).resolve(), required=True
        )
    args = parser.parse_args()
    assert platform.system() == "Darwin"
    with tempfile.TemporaryDirectory(
        dir="/private/tmp", prefix="ant-metatrial-"
    ) as tmp:
        base = Path(tmp)
        repo, bindir, home, trace = [base / n for n in ("repo", "bin", "home", "hits")]
        home.mkdir()
        bindir.mkdir()
        shim = bindir / "git"
        env = {
            "LC_ALL": "C",
            "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            "HOME": str(home),
            "STRATA_HOME": str(base / "state"),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "STRATA_TRACE": str(trace),
        }
        shim_env = {**env, "PATH": str(bindir) + ":" + env["PATH"]}

        def call(*cmd):
            return subprocess.check_output(
                cmd, cwd=base, env=env, stderr=subprocess.PIPE, timeout=120
            )

        call(GIT, "clone", "-q", "-b", "main", args.bundle, repo)
        assert call(
            GIT, "-C", repo, "rev-parse", "HEAD", "HEAD^{tree}"
        ).decode().splitlines() == [HEAD, TREE]
        names = call(GIT, "-C", repo, "ls-files", "-z").rstrip(b"\0").split(b"\0")
        assert len(names) == 6001
        expected = manifest(repo, names)
        call(args.absolute, "register", repo)
        shim.symlink_to(args.absolute)
        rows = []
        try:
            timed(
                [
                    shim,
                    "-C",
                    repo,
                    "worktree",
                    "add",
                    "--detach",
                    base / "initial",
                    "HEAD",
                ],
                shim_env,
                base,
            )
            call(args.absolute, "warm")
            for block, order in enumerate(
                itertools.permutations(("git", "absolute", "relative"))
            ):
                for arm in order:
                    shim.unlink()
                    shim.symlink_to(
                        args.relative if arm == "relative" else args.absolute
                    )
                    branch = f"trial-{len(rows)}"
                    target = base / branch
                    call(GIT, "-C", repo, "branch", branch, "HEAD")
                    before = trace.stat().st_size if trace.exists() else 0
                    entry = [
                        GIT if arm == "git" else shim,
                        "-C",
                        repo,
                        "worktree",
                        "add",
                        target,
                        branch,
                    ]
                    reply, create = timed(
                        entry, env if arm == "git" else shim_env, base
                    )
                    status, first_status = timed(
                        [GIT, "-C", target, "status", "--porcelain"], env, base
                    )
                    assert not status.stdout
                    phases = {
                        k.decode(): int(v) / 1e6
                        for k, v in re.findall(
                            rb"^ANTON_PHASE (\w+) (\d+)$", reply.stderr, re.MULTILINE
                        )
                    }
                    assert set(phases) == (set() if arm == "git" else PHASES)
                    hits = (
                        trace.read_bytes()[before:].splitlines()
                        if trace.exists()
                        else []
                    )
                    assert hits == ([] if arm == "git" else [b"seed-hit"])
                    assert manifest(target, names) == expected
                    assert (
                        call(GIT, "-C", target, "branch", "--show-current")
                        .strip()
                        .decode()
                        == branch
                    )
                    assert (
                        call(GIT, "-C", target, "rev-parse", "HEAD").strip().decode()
                        == HEAD
                    )
                    rows.append(
                        {
                            "block": block,
                            "arm": arm,
                            "create": create,
                            "first_status": first_status,
                            "create_plus_status_ms": create["wall_ms"]
                            + first_status["wall_ms"],
                            "phases_ms": phases,
                            "verified": True,
                        }
                    )
                    call(GIT, "-C", repo, "worktree", "remove", target)
        finally:
            call(args.absolute, "clear-seeds")
    report = {
        "status": "COMPLETE",
        "head": HEAD,
        "tree": TREE,
        "files": len(names),
        "manifest": expected,
        "git": subprocess.check_output([GIT, "--version"], text=True).strip(),
        "macos": platform.mac_ver()[0],
        "model": subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "hw.model"], text=True
        ).strip(),
        "sha256": {
            key: hashlib.sha256(getattr(args, key).read_bytes()).hexdigest()
            for key in ("absolute", "relative")
        },
        "rows": rows,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
