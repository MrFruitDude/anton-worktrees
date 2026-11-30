"""Guest: twelve linked worktrees of the public T3 bundle, stock versus whole-subvolume snapshots.

Runs as PID 1 in a networkless KVM guest with a private Btrfs device mounted compress=zstd:3.
Arms:
  stock          native `git worktree add` for every linked checkout
  main-subvolume the clone lives in a subvolume; each linked checkout is a snapshot of it with
                 the copied .git directory replaced by Git's own gitfile and the index reflinked
  seed-snapshot  a separate subvolume seed holds reflinked copies of the source files; each
                 linked checkout is a snapshot of that seed with the seed's refreshed index reflinked
"""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
import traceback

ROOT = Path("/fixture")
LINKED = 12
FILES = 6001
ENV = {"HOME": "/tmp/home", "PATH": "/usr/bin:/bin", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0"}
LIB = ctypes.CDLL(None, use_errno=True)
FICLONE = 0x40049409


def run(*args, cwd=None, stdin=None):
    p = subprocess.run([str(a) for a in args], env=ENV, cwd=cwd, input=stdin, capture_output=True, timeout=600)
    if p.returncode:
        raise RuntimeError((args[:4], p.returncode, p.stderr.decode(errors="replace")[-1500:]))
    return p.stdout


def git(repo, *args, stdin=None):
    return run("/usr/bin/git", "-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
               "-c", "core.hooksPath=/dev/null", *args, stdin=stdin)


def mount(src, dst, fs, flags=0, opts=None):
    Path(dst).mkdir(parents=True, exist_ok=True)
    if LIB.mount(os.fsencode(src), os.fsencode(dst), fs.encode(), flags, opts):
        raise OSError(ctypes.get_errno(), f"mount {dst}")


def syncfs():
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        assert LIB.syncfs(fd) == 0
    finally:
        os.close(fd)


def usage():
    syncfs()
    fs, = Path("/sys/fs/btrfs").glob("????????-????-????-????-????????????")
    v = {k: int((fs / "allocation" / k / "disk_used").read_text()) for k in ("data", "metadata", "system")}
    return v | {"total": sum(v.values())}


def device():
    f = Path("/sys/block/vdb/stat").read_text().split()
    return {"read_bytes": int(f[2]) * 512, "write_bytes": int(f[6]) * 512}


def cpu():
    a = os.times()
    return a.user + a.system + a.children_user + a.children_system


def measure(fn):
    d0, c0, t0 = device(), cpu(), time.perf_counter()
    value = fn()
    syncfs()
    t1, c1, d1 = time.perf_counter(), cpu(), device()
    return value, {"wall_s": t1 - t0, "cpu_s": c1 - c0, "read_bytes": d1["read_bytes"] - d0["read_bytes"],
                   "write_bytes": d1["write_bytes"] - d0["write_bytes"]}


def reflink(src, dst):
    with open(src, "rb") as s, open(dst, "xb") as d:
        fcntl.ioctl(d.fileno(), FICLONE, s.fileno())
    shutil.copystat(src, dst)


def set_noatime(repo):
    """Mark the checkout's directories and regular files no-atime so reads never unshare snapshot inodes."""
    import array
    count = 0
    for path in [repo, *repo.rglob("*")]:
        rel = path.relative_to(repo).parts
        if (rel and rel[0] == ".git") or path.is_symlink():
            continue
        fd = os.open(path, os.O_RDONLY)
        try:
            flags = array.array("l", [0])
            fcntl.ioctl(fd, 0x80086601, flags, True)  # FS_IOC_GETFLAGS
            flags[0] |= 0x80  # FS_NOATIME_FL
            fcntl.ioctl(fd, 0x40086602, flags)  # FS_IOC_SETFLAGS
        finally:
            os.close(fd)
        count += 1
    return count


def tree_entries(repo):
    rows = []
    for row in git(repo, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if row:
            desc, name = row.split(b"\t", 1)
            mode, kind, oid = desc.decode().split()
            assert kind == "blob"
            rows.append((mode, oid, os.fsdecode(name)))
    assert len(rows) == FILES
    return rows


def object_id(path, mode):
    if mode == "120000":
        data = os.fsencode(os.readlink(path))
    else:
        st = path.lstat()
        assert stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o100) == (mode == "100755"), path
        data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def verify(trees, entries):
    for tree in trees:
        assert git(tree, "status", "--porcelain=v1", "--untracked-files=all") == b"", tree
        for mode, oid, name in entries:
            assert object_id(tree / name, mode) == oid, (tree, name)
        listed = {str(p.relative_to(tree)) for p in tree.rglob("*")
                  if (not p.is_dir() or p.is_symlink()) and p.relative_to(tree).parts[0] != ".git"}
        assert listed == {name for _, _, name in entries}, (tree, len(listed))


def snapshot_worktree(repo, source, target, index_from, strip_git):
    """Register target with Git, then replace its empty directory by a snapshot of source."""
    git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", target, "HEAD")
    gitfile = (target / ".git").read_bytes()
    assert gitfile.startswith(b"gitdir: ") and list(target.iterdir()) == [target / ".git"]
    admin = Path(gitfile[8:].decode().strip())
    (target / ".git").unlink()
    target.rmdir()
    run("/usr/bin/btrfs", "-q", "subvolume", "snapshot", source, target)
    if strip_git:
        shutil.rmtree(target / ".git")
    (target / ".git").write_bytes(gitfile)
    index = admin / "index"
    if index.exists():
        index.unlink()
    reflink(index_from, index)


def edit_checks(trees, entries):
    mode, oid, name = max((e for e in entries if e[0] == "100644"), key=lambda e: (trees[0] / e[2]).stat().st_size)
    target = trees[-1] / name
    before = target.stat()
    original = target.read_bytes()
    with target.open("r+b") as f:
        f.write(bytes([original[0] ^ 1]))
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    detected = git(trees[-1], "status", "--porcelain=v1").decode()
    peers = all(object_id(t / name, mode) == oid for t in trees[:-1])
    git(trees[-1], "restore", "--", name)
    # A commit in one linked worktree must leave the others untouched.
    (trees[-2] / "anton-probe.txt").write_text("probe\n")
    git(trees[-2], "add", "anton-probe.txt")
    git(trees[-2], "commit", "-q", "-m", "probe")
    others_clean = all(git(t, "status", "--porcelain=v1") == b"" for t in trees[:-2])
    absent = not any((t / "anton-probe.txt").exists() for t in trees[:-2])
    git(trees[-2], "reset", "-q", "--hard", "HEAD~1")
    removed = trees[-3]
    git(trees[0], "worktree", "remove", removed)
    return {"same_size_mtime_restored_edit": detected, "peer_bytes_intact": peers,
            "commit_isolated": others_clean and absent, "native_remove_ok": not removed.exists(),
            "same_size_edit_detected": detected == f" M {name}\n"}


def trial(arm):
    Path(ENV["HOME"]).mkdir(parents=True)
    vol = {"empty": usage()}
    phases = {}
    repo, seed = ROOT / "repo", ROOT / "seed"
    if arm.startswith("main-subvolume"):
        run("/usr/bin/btrfs", "-q", "subvolume", "create", repo)
    _, phases["clone"] = measure(lambda: run("/usr/bin/git", "clone", "-q", "-b", "main", "/fixture.bundle", repo))
    git(repo, "config", "gc.auto", "0")
    vol["source"] = usage()
    entries = tree_entries(repo)
    if arm == "main-subvolume-noatime":
        def mark():
            count = set_noatime(repo)
            # Setting the flag changes each inode's ctime; record the new stat data once in the source
            # index so every snapshot inherits a matching stat cache.
            git(repo, "update-index", "-q", "--refresh")
            return count
        marked, phases["noatime"] = measure(mark)
        assert marked > FILES
        vol["noatime"] = usage()

    if arm == "seed-snapshot":
        def make_seed():
            run("/usr/bin/btrfs", "-q", "subvolume", "create", seed)
            for mode, _, name in entries:
                src, dst = repo / name, seed / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                if mode == "120000":
                    os.symlink(os.readlink(src), dst)
                else:
                    reflink(src, dst)
            index = ROOT / "seed.index"
            reflink(repo / ".git/index", index)
            # Rebuild the seed's stat cache through native Git; content is rehashed where stat differs.
            env =ENV | {"GIT_INDEX_FILE": str(index), "GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(seed)}
            p = subprocess.run(["/usr/bin/git", "update-index", "-q", "--really-refresh"], env=env, cwd=seed,
                               capture_output=True, timeout=600)
            assert p.returncode == 0, p.stderr
            p = subprocess.run(["/usr/bin/git", "diff-files", "--quiet"], env=env, cwd=seed, timeout=600)
            assert p.returncode == 0
            return index
        seed_index, phases["seed"] = measure(make_seed)
        vol["seed"] = usage()

    Path("/proc/sys/vm/drop_caches").write_text("3\n")
    linked, checkouts = [], []
    for i in range(LINKED):
        path = ROOT / f"worktree-{i:02d}"
        if arm == "stock":
            action = lambda: git(repo, "worktree", "add", "-q", "--detach", path, "HEAD")
        elif arm.startswith("main-subvolume"):
            action = lambda: snapshot_worktree(repo, repo, path, repo / ".git/index", True)
        else:
            action = lambda: snapshot_worktree(repo, seed, path, seed_index, False)
        _, created = measure(action)
        status, first = measure(lambda: git(path, "status", "--porcelain=v1"))
        assert status == b"", (path, status)
        checkouts.append({"create": created, "first_status": first})
        linked.append(path)
    vol["final"] = usage()
    over = {k: vol["final"][k] - vol["empty"][k] for k in vol["final"]}
    # Reading every file and directory of all 13 trees charges ordinary reads (builds, editors) to each arm.
    _, phases["read_all"] = measure(lambda: verify([repo, *linked], entries))
    vol["after_reads"] = usage()
    assert git(repo, "fsck", "--full", "--strict") == b""
    roots = sorted({p.stat().st_dev for p in linked})
    root_inodes = sorted({p.stat().st_ino for p in linked})
    edits = edit_checks(linked, entries)
    return {"arm": arm, "git": run("/usr/bin/git", "--version").decode().strip(), "files": FILES,
            "linked": LINKED, "volumes": vol, "over_empty": over, "phases": phases, "checkouts": checkouts,
            "verified_trees": 1 + LINKED, "edit_checks": edits, "distinct_linked_st_dev": len(roots),
            "linked_root_inode": root_inodes}


def main():
    try:
        mount("proc", "/proc", "proc")
        mount("sysfs", "/sys", "sysfs")
        if not Path("/dev/vdb").exists():
            mount("devtmpfs", "/dev", "devtmpfs")
        mount("tmpfs", "/tmp", "tmpfs")
        args = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
        mount("/dev/vdb", ROOT, "btrfs", 0, b"compress=zstd:3")
        print("RESULT " + json.dumps(trial(args["anton_arm"])), flush=True)
    except BaseException:
        traceback.print_exc()
    finally:
        LIB.sync()
        LIB.reboot(0x4321fedc)


if __name__ == "__main__":
    main()
