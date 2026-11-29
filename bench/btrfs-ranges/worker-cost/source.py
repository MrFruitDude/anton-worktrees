"""Compare two installed native maintenance binaries on one public T3 source tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time

TREE = "b9fd7825cf27b09c946322d8f54d52884813154b"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(binary_paths, archive, scratch, pairs):
    sha = {arm: digest(binary) for arm, binary in binary_paths.items()}
    if len(set(sha.values())) != 2 or pairs < 2:
        raise ValueError("Use different binaries and at least two pairs")
    if subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", scratch], text=True).strip() != "btrfs":
        raise ValueError("Use a disposable directory on Btrfs")
    records = []
    with tempfile.TemporaryDirectory(prefix="anton-t3-cost-", dir=scratch) as tmp:
        root = Path(tmp)
        repo = root / "repo"
        repo.mkdir()
        env = dict(HOME=tmp, XDG_CONFIG_HOME=str(root / "xdg"), PATH=os.defpath,
                   STRATA_REAL_GIT="/usr/bin/git", LANG="C", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
        def git(cwd, *args):
            return subprocess.check_output(["/usr/bin/git", "-C", cwd, *args], env=env)
        with tarfile.open(archive) as source:
            source.extractall(repo, filter="data")
        git(repo, "init", "-qb", "main")
        git(repo, "add", "-f", ".")
        git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "T3")
        assert git(repo, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
        names = [os.fsdecode(name) for name in git(repo, "ls-files", "-z").split(b"\0") if name]
        clean = {name: (digest(repo / name), stat.S_IMODE((repo / name).stat().st_mode)) for name in names}
        assert len(clean) == 6001
        size = sum((repo / name).stat().st_size for name in names)
        changed = [name for name in names if name.endswith(".ts")][:2]
        assert len(changed) == 2
        for pair in range(pairs):
            arms = list(binary_paths) if pair % 2 == 0 else list(reversed(binary_paths))
            for arm in arms:
                work = root / "linked"
                # Each arm gets a new native checkout and a new worker database.
                git(repo, "worktree", "add", "-q", "--detach", work)
                env["STRATA_HOME"] = str(root / "state")
                for name in changed:
                    with (work / name).open("ab") as file:
                        file.write(b"\n// worker cost fixture\n")
                git(work, "add", "--", changed[0])
                untracked = work / "local.tmp"
                untracked.write_text("private")
                before_status = git(work, "status", "--porcelain=v1", "-z")
                before_index = git(work, "ls-files", "--stage", "-z")
                expected = clean.copy()
                for name in changed:
                    expected[name] = (digest(work / name), clean[name][1])
                binary = binary_paths[arm]
                subprocess.run([binary, "register", repo], env=env, check=True, capture_output=True)
                cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
                start = time.monotonic_ns()
                passes = []
                pass_times = []
                for _ in range(16):
                    pass_start = time.monotonic_ns()
                    output = subprocess.check_output([binary, "maintain"], env=env)
                    pass_times.append((time.monotonic_ns() - pass_start) / 1e6)
                    report, = [r for line in output.splitlines() if "files_checked" in (r := json.loads(line))]
                    passes.append(report)
                    if report["status"] == "idle":
                        break
                    assert report["status"] in ("complete", "limited"), report
                elapsed = (time.monotonic_ns()-start)/1e6
                end = resource.getrusage(resource.RUSAGE_CHILDREN)
                assert passes[-1]["status"] == "idle"
                assert before_status == git(work, "status", "--porcelain=v1", "-z")
                assert before_index == git(work, "ls-files", "--stage", "-z")
                assert untracked.read_text() == "private" and not git(repo, "status", "--porcelain")
                assert any(p["bytes_accepted"] for p in passes)
                assert all((digest(work / n), stat.S_IMODE((work / n).stat().st_mode)) == expected[n] for n in names)
                assert all(digest(repo / n) == clean[n][0] for n in names)
                records.append(dict(pair=pair+1, arm=arm, elapsed_ms=elapsed,
                                    cpu_ms=((end.ru_utime-cpu.ru_utime)+(end.ru_stime-cpu.ru_stime))*1000,
                                    passes=passes, pass_wall_ms=pass_times, verified_files_per_tree=len(names),
                                    mixed_git_state_verified=True))
                git(repo, "worktree", "remove", "--force", work)
                shutil.rmtree(root / "state")
    return dict(archive_sha256=digest(archive), tree=TREE, bytes_in_one_tree=size,
                binary_sha256=sha, kernel=os.uname().release, trials=records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "archive", "scratch", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument("--candidate-first", action="store_true")
    a = parser.parse_args()
    binaries = {"rc5": a.baseline.resolve(), "candidate": a.candidate.resolve()}
    if a.candidate_first:
        binaries = dict(reversed(binaries.items()))
    results = run(binaries, a.archive.resolve(), a.scratch.resolve(), a.pairs)
    with a.output.open("x") as out:
        json.dump(results, out, indent=2)
        out.write("\n")
