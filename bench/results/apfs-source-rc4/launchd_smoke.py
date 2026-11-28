#!/usr/bin/env python3
"""Verify the registered APFS maintenance route through a disposable launchd job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from eligibility import xattr_names
from t3_builtin_cache import apfs_stream


def run(binary, fixture, base, expected_source_share):
    home, repo, state, shim = (base / n for n in ("home", "repo", "state", "shim"))
    for folder in (home, shim):
        folder.mkdir()
    (shim / "git").symlink_to(binary)
    env = dict(HOME=str(home), STRATA_HOME=str(state), LANG="C", PATH="/usr/bin:/bin:/usr/sbin:/sbin",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    trace = base / "hits"
    dispatched_env = dict(env, PATH=f"{shim}:{env['PATH']}", STRATA_TRACE=str(trace))
    label = f"dev.anton.research.smoke.{uuid.uuid4().hex}"
    domain = f"gui/{os.getuid()}"
    service = f"{domain}/{label}"

    def command(*argv, **kwargs):
        return subprocess.check_output(argv, env=env, timeout=40, **kwargs)

    def git(*argv):
        return command("/usr/bin/git", *argv)

    def invoke_git(*argv):
        return subprocess.check_output([shim / "git", "-C", repo, *argv],
                                       env=dispatched_env, timeout=40, stderr=subprocess.PIPE)

    def published():
        return list(state.glob("seeds/*/rust-v1/*/*/index.sha256"))

    def same_clones(left, right):
        return sum(apfs_stream(left / p)[0] == apfs_stream(right / p)[0] for p in files)

    def check(tree):
        assert git("-C", tree, "rev-parse", "HEAD") == head
        assert git("-C", tree, "ls-files", "--stage", "-z") == index
        assert git("-C", tree, "status", "--porcelain=v1", "-z") == b""
        for path in files:
            assert (tree / path).read_bytes() == (repo / path).read_bytes()
            assert stat.S_IMODE((tree / path).stat().st_mode) == stat.S_IMODE((repo / path).stat().st_mode)

    git("init", "--quiet", "-b", "main", repo)
    files = []
    for entry in git("-C", fixture, "ls-tree", "-rlz", "HEAD").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, _, size = meta.split()
        if name.endswith(b".ts") and mode == b"100644" and kind == b"blob" and 8192 <= int(size) <= 32768:
            files.append(os.fsdecode(name))
        if len(files) == 12:
            break
    assert len(files) == 12
    for path in files:
        dest = repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(git("-C", fixture, "show", f"HEAD:{path}"))
    git("-C", repo, "add", "--", *files)
    git("-C", repo, "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
        "commit", "--quiet", "-m", "Public fixture subset")
    head = git("-C", repo, "rev-parse", "HEAD")
    index = git("-C", repo, "ls-files", "--stage", "-z")
    command(binary, "register", repo)
    first, repeat = base / "first", base / "repeat"
    for branch in ("first", "repeat"):
        git("-C", repo, "branch", branch, "HEAD")

    invoke_git("worktree", "add", "--", first, "first")
    check(first)
    assert not published() and not trace.exists() and same_clones(repo, first) == 0
    descriptor = base / "job.plist"
    logs = base / "launchd.log"
    descriptor.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": [str(binary), "maintain"],
        "EnvironmentVariables": env, "RunAtLoad": True, "StartInterval": 900,
        "ProcessType": "Background", "Nice": 15, "WorkingDirectory": str(base),
        "StandardOutPath": str(logs), "StandardErrorPath": str(base / "launchd-error.log"),
    }))
    loaded = False
    try:
        command("/bin/launchctl", "bootstrap", domain, descriptor)
        loaded = True
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = command("/bin/launchctl", "print", service).decode()
            runs = re.search(r"(?m)^\s*runs = (\d+)", job)
            exit_code = re.search(r"(?m)^\s*last exit code = (-?\d+)", job)
            if runs and int(runs[1]) == 1 and exit_code:
                assert int(exit_code[1]) == 0
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("disposable launchd maintenance did not finish")
        assert logs.exists()
        worker = [json.loads(line) for line in logs.read_text().splitlines()]
        assert any(line.get("requested_warm") is True for line in worker)
        assert any(line.get("warm") is True for line in worker)
        index_marker, = published()
        seed = index_marker.parent / "tree"
        assert not trace.exists()
        source_seed = same_clones(repo, seed)
        assert source_seed == expected_source_share
        assert same_clones(first, seed) == 0
        invoke_git("worktree", "add", "--", repeat, "repeat")
        check(repeat)
        assert trace.read_text().splitlines() == ["seed-hit"]
        assert same_clones(seed, repeat) == len(files)
        assert same_clones(repo, repeat) == expected_source_share

        fixture_file = files[0]
        original = (repo / fixture_file).read_bytes()
        edited = repeat / fixture_file
        with edited.open("r+b") as stream:
            stream.write(bytes([original[0] ^ 1]))
        assert git("-C", repeat, "status", "--porcelain=v1", "-z") == b" M " + os.fsencode(fixture_file) + b"\0"
        assert all((root / fixture_file).read_bytes() == original for root in (repo, first, seed))
        git("-C", repeat, "restore", "--", fixture_file)
        check(repeat)
        listing = git("-C", repo, "worktree", "list", "--porcelain", "-z")
        assert all(b"worktree " + os.fsencode(path) + b"\0" in listing for path in (repo, first, repeat))
        return {
            "launchd_runs": int(runs[1]), "launchd_last_exit_code": int(exit_code[1]), "daemon_reports": worker,
            "git": git("--version").decode().strip(), "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "binary_xattr_names": xattr_names(binary), "source_sample_xattr_names": xattr_names(repo / fixture_file),
            "seed_sample_xattr_names": xattr_names(seed / fixture_file), "files": len(files),
            "logical_bytes": sum((repo / p).stat().st_size for p in files),
            "first_checkout_seed_matches": 0, "source_seed_clone_matches": source_seed,
            "repeat_seed_clone_matches": len(files), "repeat_source_clone_matches": expected_source_share,
            "verified_seed_hits": 1, "native_edit_and_restore": True, "checked_git_modes_and_index": True,
        }
    finally:
        if loaded:
            command("/bin/launchctl", "bootout", service, stderr=subprocess.PIPE)
            assert subprocess.run(["/bin/launchctl", "print", service], env=env, timeout=30,
                                  capture_output=True).returncode != 0
        command(binary, "clear-seeds")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--expected-source-share", type=int, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="launchd-") as temp:
        row = run(args.binary.resolve(), args.fixture.resolve(), Path(temp).resolve(), args.expected_source_share)
    row["disposable_job_unloaded"] = True
    print(json.dumps(row, indent=2))


if __name__ == "__main__":
    main()
