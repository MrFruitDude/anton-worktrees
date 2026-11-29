"""Check a replacement installed after warming through the normal Git adapter."""

import argparse, json, os, shutil, subprocess, tempfile
from pathlib import Path


def run(root, cli, kind, hide):
    home, repo = root / "home", root / "repo"
    home.mkdir()
    env = dict(
        HOME=str(home),
        LANG="C",
        PATH=os.environ["PATH"],
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        STRATA_HOME=str(root / "state"),
        STRATA_TRACE=str(root / "hits"),
        GIT_AUTHOR_NAME="Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
        GIT_COMMITTER_NAME="Fixture",
        GIT_COMMITTER_EMAIL="fixture@example.invalid",
    )
    git = shutil.which("git")

    def cmd(*args):
        return subprocess.check_output(args, env=env, stderr=subprocess.PIPE)

    cmd(git, "init", "-q", "-b", "main", repo)
    first = repo / "file"
    first.write_bytes(b"original")
    cmd(git, "-C", repo, "add", ".")
    cmd(git, "-C", repo, "commit", "-qm", "one")
    orig = cmd(git, "-C", repo, "rev-parse", "HEAD").strip()
    first.write_bytes(b"replacement")
    cmd(git, "-C", repo, "add", ".")
    tree = cmd(git, "-C", repo, "write-tree").strip()
    repl = cmd(git, "-C", repo, "commit-tree", tree, "-m", "replacement").strip()
    cmd(git, "-C", repo, "reset", "--hard", "HEAD")
    if hide:
        cmd(git, "-C", repo, "config", "transfer.hideRefs", "refs/replace")
    cmd(cli, "register", repo)
    assert b"true" in cmd(cli, "warm")

    def add(dst):
        cmd(
            cli, "dispatch", git, "-C", repo, "worktree", "add", "--detach", dst, "HEAD"
        )

    add(root / "positive")
    assert (root / "positive/file").read_bytes() == b"original"
    assert (root / "hits").read_text().splitlines() == ["seed-hit"]
    cmd(git, "-C", repo, "replace", orig, repl)
    if kind == "packed":
        cmd(git, "-C", repo, "pack-refs", "--all", "--prune")
        loose = repo / ".git/refs/replace"
        if loose.exists():
            loose.rmdir()
        assert (
            not loose.exists()
            and b" refs/replace/" in (repo / ".git/packed-refs").read_bytes()
        )
    add(root / "test")
    cmd(git, "-C", repo, "worktree", "add", "--detach", root / "control", "HEAD")
    assert all(
        (root / n / "file").read_bytes() == b"replacement" for n in ("test", "control")
    )
    assert (root / "hits").read_text().splitlines() == ["seed-hit"]
    assert cmd(git, "-C", root / "test", "status", "--porcelain") == b""
    cmd(cli, "clear-seeds")
    return dict(
        kind=kind,
        hide_refs=hide,
        first_seed_hit=True,
        replacement_used_native_git=True,
        correct_edited_tree=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--scratch", type=Path, required=True)
    a = p.parse_args()
    out = []
    for k in ("loose", "packed"):
        for hide in (False, True):
            with tempfile.TemporaryDirectory(dir=a.scratch) as t:
                out.append(run(Path(t).resolve(), a.candidate.resolve(), k, hide))
    print(json.dumps(out, indent=2))
