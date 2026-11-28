"""Exercise discovery through real Git on Btrfs, with optional isolated bind mount."""
import argparse
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
DATA = random.Random(221).randbytes(65536)


def test(root, binary, case):
    watch = root / "watch"
    watch.mkdir()
    repo = watch / "repo"
    project = watch / "group"
    project.mkdir()
    linked = project / "linked"
    state = root / "state"
    env = {"HOME": str(root), "STRATA_HOME": str(state), "PATH": "/usr/bin:/bin",
           "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_OPTIONAL_LOCKS": "0"}

    def cmd(*args):
        process = subprocess.run(args, env=env, capture_output=True, text=True, timeout=30)
        assert process.returncode == 0, (args, process.stdout, process.stderr)
        return process.stdout

    def git(path, *args):
        return cmd("/usr/bin/git", "-C", path, "-c", "user.name=Fixture",
                   "-c", "user.email=fixture@example.invalid", *args)

    git(watch, "init", "-qb", "main", repo)
    (repo / "data").write_bytes(DATA)
    git(repo, "add", "data")
    git(repo, "commit", "-qm", "Fixture")
    git(repo, "worktree", "add", "-q", "--detach", linked)
    cmd(binary, "watch", watch)
    mounted = False
    if case == "group-writable":
        project.chmod(0o770)
    elif case == "search-denied":
        assert os.geteuid() != 0
        project.chmod(0o400)
    elif case == "symlink":
        alternate = watch / ".hidden"
        project.rename(alternate)
        project.symlink_to(alternate, target_is_directory=True)
    elif case in ("non-directory", "fifo"):
        shutil.rmtree(project)
        if case == "fifo":
            os.mkfifo(project, 0o600)
        else:
            project.write_text("regular means not a directory\n")
        # Revisit a persisted directory name after its type has changed.
        (state / "discovery.json").write_text(json.dumps({
            "depth": 2, "next": 0,
            "scans": {str(watch): {"stack": [{"path": "group"}]}},
        }))
    elif case == "bind-mount":
        dev = project.stat().st_dev
        cmd("/usr/bin/mount", "-n", "--bind", project, project)
        mounted = True
        assert project.stat().st_dev == dev
        assert cmd("/usr/bin/findmnt", "-nr", "-o", "FSTYPE", "-T", project).strip() == "btrfs"
    data = []
    try:
        for _ in range(8):
            data.extend(json.loads(line) for line in cmd(binary, "maintain").splitlines())
            cursor = json.loads((state / "discovery.json").read_text())
            if cursor["scans"][str(watch)].get("rescan_at"):
                break
        else:
            raise AssertionError(f"discovery failed to settle: {case}")
    finally:
        if case in ("group-writable", "search-denied"):
            project.chmod(0o700)
        if mounted:
            cmd("/usr/bin/umount", "-n", project)
    if case == "btrfs":
        assert data and any(report["bytes_accepted"] == len(DATA) for report in data), data
        assert git(linked, "status", "--porcelain") == ""
        assert (repo / "data").read_bytes() == (linked / "data").read_bytes() == DATA
    else:
        assert not data, (case, data)
        assert not (state / "repositories.json").exists()
    return {"case": case, "automatically_registered": bool(data), "reports": data}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binaries", nargs="+", type=Path)
    parser.add_argument("--bind-mount-parent-namespace")
    args = parser.parse_args()
    if args.bind_mount_parent_namespace:
        assert os.readlink("/proc/self/ns/mnt") != args.bind_mount_parent_namespace
        cases = ("btrfs", "bind-mount")
    else:
        cases = ("btrfs", "group-writable", "search-denied", "symlink", "non-directory", "fifo")
    rows = []
    for binary in args.binaries:
        for case in cases:
            with tempfile.TemporaryDirectory(prefix="discovery-guards-", dir=HERE) as temporary:
                rows.append(test(Path(temporary), binary.resolve(strict=True), case) | {"arm": binary.name})
    print(json.dumps(rows, indent=2))
