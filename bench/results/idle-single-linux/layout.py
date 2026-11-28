"""Compare ordinary Git collection with the single-worktree idle shortcut on Linux."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def run(*command, env):
    return subprocess.run(command, env=env, capture_output=True, check=True)


def traces(trace):
    starts = [
        json.loads(s)["argv"]
        for s in trace.read_text().splitlines()
        if json.loads(s)["event"] == "start"
    ]
    return sum("worktree" in args and "list" in args for args in starts)


def compare(base, candidate, scratch):
    results = []
    with tempfile.TemporaryDirectory(dir=scratch) as temp:
        wd = Path(temp)
        repo, state, real = wd / "repo", wd / "state", Path("/usr/bin/git")
        env = {
            "HOME": temp,
            "PATH": "/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "LANG": "C",
            "STRATA_HOME": str(state),
        }
        main_git = lambda *args: run(real, "-C", repo, *args, env=env)
        run(real, "init", "-q", repo, env=env)
        run(base, "register", repo, env=env)

        def trial(name, worktrees, counts, extra=None):
            reports = []
            sample = {"case": name, "git_list_processes": {}}
            for label, binary in [("rc3", base), ("candidate", candidate)]:
                trace = wd / (label + name + ".trace")
                private = wd / (label + name + "-state")
                shutil.copytree(state, private)
                out = run(
                    binary,
                    "maintain",
                    env={
                        **env,
                        **(extra or {}),
                        "GIT_TRACE2_EVENT": str(trace),
                        "STRATA_HOME": str(private),
                    },
                )
                reports.append((out.stdout, out.stderr))
                assert not out.stderr, out.stderr
                report = json.loads(out.stdout)
                assert report["worktrees"] == worktrees, report
                sample["git_list_processes"][label] = traces(trace)
            assert reports[0] == reports[1], name
            assert list(sample["git_list_processes"].values()) == counts, sample
            sample["worktrees"] = worktrees
            results.append(sample)

        trial("unborn-no-index", 0, [1, 0])
        (repo / "asset").write_text("data\n")
        main_git("add", "asset")
        main_git(
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        trial("standard", 1, [1, 0])
        common = repo / ".git"
        directory = common / "worktrees"
        directory.mkdir()
        trial("empty-existing-admin-dir", 1, [1, 1])
        directory.rmdir()
        directory.symlink_to("missing-target")
        trial("dangling-admin-link", 1, [1, 1])
        directory.unlink()
        bindir = wd / "bin"
        bindir.mkdir()
        wrapper = bindir / "git"
        wrapper.write_text('#!/bin/sh\nexec /usr/bin/git "$@"\n')
        wrapper.chmod(0o755)
        trial(
            "alternate-git-wrapper", 1, [1, 1], {"PATH": str(bindir) + ":/usr/bin:/bin"}
        )
        main_git("worktree", "add", "--detach", "--lock", str(wd / "sibling"))
        trial("locked-detached", 2, [1, 1])
        main_git("worktree", "unlock", str(wd / "sibling"))
        main_git("worktree", "remove", str(wd / "sibling"))
        assert not directory.exists()
        trial("after-native-removal", 1, [1, 0])
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("baseline", "candidate", "scratch"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            compare(
                args.baseline.resolve(),
                args.candidate.resolve(),
                args.scratch.resolve(),
            ),
            indent=2,
        )
    )
