"""Qualify the experimental installed worker with small synthetic Git worktrees."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import stat
import subprocess
import tempfile

BLOCK = 4096


def owned_snapshot(path):
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_atime_ns, info.st_mtime_ns, info.st_ctime_ns)


def byte_digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOATIME | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def test(root, binary):
    assert os.statvfs(root).f_frsize == BLOCK
    home, bin_dir, state = (root / name for name in ("home", "bin", "state"))
    home.mkdir()
    bin_dir.mkdir()
    stub = bin_dir / "systemctl"
    stub.write_text("""#!/bin/sh
case "$*" in
  "--user show --all -p LoadState -p FragmentPath strata-worktrees.service" | \
  "--user show --all -p LoadState -p FragmentPath strata-worktrees.timer")
    printf 'LoadState=not-found\nFragmentPath=\n';;
  "--user daemon-reload" | "--user enable --now strata-worktrees.timer" | \
  "--user start strata-worktrees.service" | "--user disable --now strata-worktrees.timer" | \
  "--user stop strata-worktrees.service") ;;
  *) printf 'unexpected fixture systemctl call: %s\n' "$*" >&2; exit 1;;
esac
""")
    stub.chmod(0o700)
    env = {"HOME": str(home), "STRATA_HOME": str(state), "PATH": f"{bin_dir}:/usr/bin:/bin",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_OPTIONAL_LOCKS": "0", "LANG": "C"}
    if os.environ.get("ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS"):
        env["ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS"] = "1"

    def run(*args):
        job = subprocess.run(args, env=env, capture_output=True, text=True, check=False, timeout=30)
        if job.returncode:
            raise RuntimeError(f"{args!r}: {job.stderr}\n{job.stdout}")
        return job.stdout

    source, destination = root / "source", root / "destination"
    run("/usr/bin/git", "init", "-q", "-b", "main", source)

    def git(directory, *args):
        return run("/usr/bin/git", "-C", directory, "-c", "user.name=Fixture",
                   "-c", "user.email=fixture@example.invalid", *args)

    rng = random.Random(761)
    original = rng.randbytes(BLOCK * 1024)
    mixed = b"".join(rng.randbytes(BLOCK) if index % 2 else original[index * BLOCK:(index + 1) * BLOCK]
                     for index in range(1024))
    negative = rng.randbytes(BLOCK * 64)
    base = {"a-negative": negative, "b-overlap": original + b"source tail",
            "c-short": b"short source", "d-symlink": original, "e-fifo": original}
    other = {"a-negative": rng.randbytes(len(negative)), "b-overlap": mixed + b"longer destination tail",
             "c-short": b"short destination", "d-symlink": mixed, "e-fifo": mixed}
    for name, payload in base.items():
        (source / name).write_bytes(payload)
    git(source, "add", ".")
    git(source, "commit", "-qm", "base fixture")
    git(source, "worktree", "add", "-qb", "fixture", destination)
    for name, payload in other.items():
        (destination / name).write_bytes(payload)
    git(destination, "add", ".")
    git(destination, "commit", "-qm", "different tracked blobs")
    outside = root / "outside"
    outside.write_bytes(original)
    watched = [source / name for name in base] + [destination / name for name in other] + [outside]
    (destination / "d-symlink").unlink()
    (destination / "d-symlink").symlink_to(outside)
    (destination / "e-fifo").unlink()
    os.mkfifo(destination / "e-fifo")
    run(binary, "install")
    timer = home / ".config/systemd/user/strata-worktrees.timer"
    assert "OnUnitInactiveSec=15min\n" in timer.read_text()
    installed = home / ".local/bin/anton-worktrees"
    run(installed, "register", source)

    def maintain():
        lines = run(installed, "maintain").splitlines()
        assert len(lines) == 1, lines
        report = json.loads(lines[0])
        partial = report["partial"]
        assert partial["ioctl_calls"] <= 128
        assert partial["index_rows_examined"] <= 2048
        assert partial["bytes_submitted"] + partial["comparison_read_bytes"] <= 16 * 1024 * 1024
        assert partial["files_checked"] + report["files_checked"] <= 2048
        assert partial["bytes_submitted"] + report["bytes_submitted"] + report["bytes_skipped_mapped_shared"] <= 128 * 1024 * 1024
        return report

    def verify(before, digests):
        for path, expected in before.items():
            actual = owned_snapshot(path)
            assert actual == expected, (path.name, expected, actual)
        assert {p: byte_digest(p) for p in digests} == digests

    before = {p: owned_snapshot(p) for p in watched}
    digests = {p: byte_digest(p) for p in watched if stat.S_ISREG(before[p][2])}
    first = maintain()
    verify(before, digests)
    databases = list(state.rglob("*-v5.sqlite3")) or list(state.rglob("*-v4.sqlite3"))
    assert len(databases) == 1, databases
    database = databases[0]
    expected_version = 5 if database.name.endswith("-v5.sqlite3") else 4

    def progress():
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (expected_version,)
            _, state_json = db.execute("SELECT cursor,active FROM partial_cursor WHERE id=1").fetchone()
        return json.loads(state_json) if state_json else None

    saved = progress()
    assert first["limited"] and saved and saved["offset"] > 0, first
    assert first["partial"]["bailed_pairs"] == 1
    assert first["partial"]["bytes_accepted"] > 0
    restarted = maintain()
    verify(before, digests)
    resumed = progress()
    assert resumed and resumed["stamp"] == saved["stamp"] and resumed["offset"] > saved["offset"]

    with (destination / "b-overlap").open("r+b") as handle:
        handle.seek(8192)
        handle.write(b"dirty edit")
        handle.flush()
        os.fsync(handle.fileno())
    expected_status = git(destination, "status", "--porcelain")
    assert all(name in expected_status for name in ("b-overlap", "d-symlink", "e-fifo"))
    before = {p: owned_snapshot(p) for p in watched}
    digests[destination / "b-overlap"] = byte_digest(destination / "b-overlap")
    after_edit = maintain()
    verify(before, digests)
    new_progress = progress()
    assert new_progress and new_progress["stamp"] != resumed["stamp"]

    following = []
    for _ in range(16):
        result = maintain()
        verify(before, digests)
        following.append(result)
        if not result["limited"]:
            break
    assert progress() is None
    idle = maintain()
    assert idle["status"] == "idle" and all(not value for value in idle["partial"].values())
    git(destination, "update-index", "--force-write-index")
    cached = maintain()
    verify(before, digests)
    assert cached["reindexed_worktrees"] == 1 and cached["partial"]["cached_pairs"] >= 2
    assert cached["partial"]["ioctl_calls"] == 0 and cached["partial"]["short_files"] == 1
    assert git(destination, "status", "--porcelain") == expected_status

    changed = destination / "a-negative"
    changed.write_bytes(negative + b"new revision")
    git(destination, "add", "--", changed.name)
    git(destination, "commit", "-qm", "changed tracked blob")
    new = maintain()
    assert new["reindexed_worktrees"] == 1
    assert new["partial"]["bytes_accepted"] == len(negative)
    assert byte_digest(source / changed.name) == hashlib.sha256(negative).hexdigest()
    assert byte_digest(changed) == hashlib.sha256(negative + b"new revision").hexdigest()
    assert all(not value for value in maintain()["partial"].values())
    run(installed, "uninstall")
    assert not timer.exists() and not installed.exists()
    return {"first": first, "restart": restarted, "after_dirty_edit": after_edit,
            "continued_passes": following, "cached_index_rewrite": cached,
            "new_tracked_revision": new, "idle": idle, "verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="anton-partial-", dir=args.parent.resolve()) as directory:
        print(json.dumps(test(Path(directory), args.binary.resolve(strict=True)), indent=2))


if __name__ == "__main__":
    main()
