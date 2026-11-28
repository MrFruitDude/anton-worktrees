"""Measure Btrfs worker comparisons on private and already shared, odd-size files."""
import argparse
import hashlib
import json
import os
import random
import resource
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def run(base_binary, candidate, parent, pairs):
    before_sha = hashlib.sha256(base_binary.read_bytes()).hexdigest()
    after_sha = hashlib.sha256(candidate.read_bytes()).hexdigest()
    if before_sha == after_sha or pairs < 2:
        raise ValueError("Use two distinct builds and at least two ordered pairs")
    trials = []
    with tempfile.TemporaryDirectory(dir=parent, prefix="anton-eof-") as temp:
        root = Path(temp)
        repo = root / "repo"
        repo.mkdir()
        git = shutil.which("git", path=os.defpath)
        env = dict(os.environ, HOME=temp, XDG_CONFIG_HOME=str(root / "xdg"),
                   GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   STRATA_REAL_GIT=git, LC_ALL="C", PATH=os.defpath)

        def invoke(*args, **kwargs):
            return subprocess.check_output(args, env=env, **kwargs)

        invoke(git, "init", "-q", repo)
        rng = random.Random(23)
        digests = {}
        for i in range(96):
            path = repo / f"asset-{i:03d}"
            data = rng.randbytes(131072 + 101 + i)
            path.write_bytes(data)
            digests[path.name] = hashlib.sha256(data).digest()
        invoke(git, "-C", repo, "add", ".")
        invoke(git, "-C", repo, "-c", "user.name=Test", "-c",
               "user.email=test@example.invalid", "commit", "-qm", "fixture")
        checkout = root / "linked"
        for layout in ("shared", "independent"):
            for pair in range(pairs):
                order = [("before", base_binary), ("after", candidate)]
                for label, binary in order[::(-1 if pair % 2 else 1)]:
                    invoke(git, "-C", repo, "worktree", "add", "-q", "--detach", checkout)
                    if layout == "shared":
                        invoke("cp", "--reflink=always", "--target-directory", checkout,
                               *(repo / name for name in digests))
                    invoke("sync", "-f", checkout)
                    state = root / f"state-{layout}-{pair}-{label}"
                    env["STRATA_HOME"] = str(state)
                    invoke(binary, "register", repo)
                    cpu_start = resource.getrusage(resource.RUSAGE_CHILDREN)
                    start = time.monotonic()
                    lines = invoke(binary, "maintain").splitlines()
                    elapsed = time.monotonic() - start
                    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
                    reports = [json.loads(line) for line in lines]
                    record = next(r for r in reports if "files_checked" in r)
                    assert record["files_checked"] == len(digests) and record["status"] == "complete", record
                    payload = sum((repo / name).stat().st_size for name in digests)
                    if layout == "shared" and label == "after":
                        assert record["bytes_submitted"] == 0 and record["bytes_skipped_mapped_shared"] == payload
                    else:
                        assert record["bytes_accepted"] == payload, record
                    for name, digest in digests.items():
                        assert hashlib.sha256((checkout / name).read_bytes()).digest() == digest
                    assert not invoke(git, "-C", checkout, "status", "--porcelain")
                    trials.append(dict(layout=layout, arm=label, pair=pair, wall_s=elapsed,
                        cpu_s=cpu.ru_utime + cpu.ru_stime - cpu_start.ru_utime - cpu_start.ru_stime,
                        **record))
                    invoke(git, "-C", repo, "worktree", "remove", checkout)
    return dict(files=96, pairs=pairs,
                before_binary_sha256=before_sha, after_binary_sha256=after_sha, trials=trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.before.resolve(), args.after.resolve(), args.scratch.resolve(), args.pairs)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
