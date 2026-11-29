"""Exercise competing claims, unconsumed cleanup and cold cache compatibility on APFS."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier


def main():
    parser = argparse.ArgumentParser()
    for x in ("binary", "scratch", "out"):
        parser.add_argument(x, type=Path)
    a = parser.parse_args()
    git = Path("/usr/bin/git")
    results = []
    for iteration in range(6):
        with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
            root = Path(tmp).resolve()
            home, repo, state = root / "home", root / "repo", root / "state"
            home.mkdir()
            env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(home), LANG="C",
                       STRATA_HOME=str(state), STRATA_TRACE=str(root / "hits"), GIT_CONFIG_NOSYSTEM="1",
                       GIT_CONFIG_GLOBAL="/dev/null", ANTON_BENCH_STANDBY="1", ANTON_BENCH_RETAIN_WRITER="1")
            def run(*args):
                return subprocess.run(args, env=env, capture_output=True, check=True).stdout
            def bundle():
                keys = list(state.rglob("index.sha256"))
                assert len(keys) == 1
                return keys[0].parent
            def warm():
                run(a.binary, "register", repo)
                assert any(json.loads(x).get("warm") for x in run(a.binary, "warm").splitlines())
            run(git, "init", "-q", "-b", "main", repo)
            sample = "payload"
            original = hashlib.shake_256(b"writer-test").digest(1048576)
            (repo / sample).write_bytes(original)
            (repo / "link").symlink_to(sample)
            run(git, "-C", repo, "add", ".")
            run(git, "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=f@example.invalid", "commit", "-qm", "sample")
            warm()
            key = bundle()
            assert (key / "benchmark-slot/tree" / sample).is_file()
            run(a.binary, "clear-seeds")
            assert not key.exists()
            warm()
            key = bundle()
            marker = (key / "benchmark-slot/tree" / sample).stat().st_ino
            paths = [root / f"wt-{i}" for i in range(4)]
            barrier = Barrier(4)

            def create(path):
                barrier.wait(timeout=20)
                run(a.binary, "dispatch", git, "-C", repo, "worktree", "add", "--detach", path, "HEAD")

            with ThreadPoolExecutor(4) as pool:
                list(pool.map(create, paths))
            hits = (root / "hits").read_text().splitlines().count("seed-hit")
            assert hits == 4, hits
            same = [p for p in paths if (p / sample).stat().st_ino == marker]
            assert len(same) == 1 and not (key / "benchmark-slot").exists()
            # Keep the source, cache and non-winning checkouts under independent file descriptors.
            untouched = [repo / sample, key / "tree" / sample, *[p / sample for p in paths if p not in same]]
            with (same[0] / sample).open("r+b", buffering=0) as writer:
                times = (same[0] / sample).stat()
                writer.write(b"X" if original[0] != 88 else b"Z")
                os.utime(same[0] / sample, ns=(times.st_atime_ns, times.st_mtime_ns))
                assert run(git, "-c", "core.trustctime=false", "-C", same[0], "status", "--porcelain") == b" M payload\n"
            assert all(p.read_bytes() == original for p in untouched)
            assert all((p / "link").readlink() == Path(sample) for p in paths)
            run(git, "-C", same[0], "add", "payload")
            assert run(git, "-C", same[0], "status", "--porcelain") == b"M  payload\n"
            run(git, "-C", same[0], "reset", "--hard", "HEAD")
            run(a.binary, "clear-seeds")
            assert not key.exists()
            assert all((p / sample).read_bytes() == original and not run(git, "-C", p, "status", "--porcelain") for p in paths)
            results.append(dict(checkouts=4, hits=hits, writers=len(same), restored_mtime_detected=True,
                                peer_isolation=True, staged_edit=True, clear_before_and_after_claim=True))
    a.out.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
