"""Exercise Linux service continuation, unregister, and per-activation limits."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def probe(parent, binary):
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        base = Path(temp)
        env = dict(HOME=temp, STRATA_HOME=str(base / "state"), PATH="/usr/bin:/bin",
                   LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        def run(*args, options=env):
            return subprocess.run(args, env=options, capture_output=True, check=True, timeout=60).stdout
        repos = [base / name for name in ("a", "b")]
        for repo in repos:
            run("git", "init", "-q", "-b", "main", repo)
            (repo / "file").write_bytes(b"a"*8192)
            run("git", "-C", repo, "add", "file")
            run("git", "-C", repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "test")
            for i in range(7):
                run("git", "-C", repo, "worktree", "add", "-q", "--detach",
                    base / f"{repo.name}-linked-{i}", "HEAD")
            run(binary, "register", repo)
        wrapper = base / "bin"
        wrapper.mkdir()
        git = wrapper / "git"
        git.write_text('''#!/bin/sh
case "$*" in
  *"rev-parse --is-inside-work-tree --path-format=absolute --git-common-dir")
    printf '%s\\n' "$2" >> "$SEEN"
    if [ "$2" = "$SECOND" ] && [ ! -e "$ONCE" ]; then
      touch "$ONCE"
      PATH=/usr/bin:/bin "$WORKER" unregister "$FIRST" || exit 1
    fi ;;
esac
exec /usr/bin/git "$@"
''')
        git.chmod(0o700)
        seen = base / "seen"
        observed = env | dict(PATH=f"{wrapper}:/usr/bin:/bin", WORKER=str(binary),
                              FIRST=str(repos[0]), SECOND=str(repos[1]),
                              SEEN=str(seen), ONCE=str(base / "once"))
        def reports(*opts):
            return [json.loads(line) for line in run(binary, "maintain", *opts, options=observed).splitlines()]
        initial = reports("--backlog")
        assert 2 <= len(initial) <= 9 and all(r["status"] == "limited" for r in initial[:2])
        paths = seen.read_text().splitlines()
        assert paths[:2] == [str(r) for r in repos] and paths.count(str(repos[0])) == 1, paths
        assert all(p == str(repos[1]) for p in paths[2:])
        assert len(reports()) == 1
        for _ in range(15):
            rows = reports("--backlog")
            assert 1 <= len(rows) <= 8
            if rows[-1]["status"] != "limited":
                break
        else:
            raise AssertionError("backlog did not finish")
        idle = reports("--backlog")
        assert len(idle) == 1 and idle[0]["status"] == "idle"
        print(json.dumps(dict(initial_slices=len(initial), initial_root_visits=len(paths),
                              removed_root_visits=paths.count(str(repos[0])), idle_slices=len(idle))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("binary", "parent"):
        parser.add_argument("--"+flag, required=True, type=Path)
    args = parser.parse_args()
    probe(args.parent.resolve(), args.binary.resolve())
