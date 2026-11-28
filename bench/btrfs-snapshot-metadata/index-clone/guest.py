"""Private-fixture qualification for reflinking an immutable seed's native Git index."""
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import time
import snapshot_helpers as h

ROOT = h.ROOT
NO_LOCKS = h.ENV | {"GIT_OPTIONAL_LOCKS": "0"}
PROBE = Path("common/f127")


def status(tree, option=None):
    config = ("-c", option) if option else ()
    return h.git(tree, *config, "status", "--porcelain=v1", "--untracked-files=all", env=NO_LOCKS)


def tuple_for(path):
    marker = path.stat()
    return [marker.st_dev, marker.st_ino, marker.st_ctime_ns, marker.st_mtime_ns, marker.st_size]


def freeze(seed):
    h.git(seed, "config", "--worktree", "core.fsmonitor", "false")
    h.git(seed, "config", "--worktree", "core.untrackedCache", "false")
    h.git(seed, "config", "--worktree", "core.splitIndex", "false")
    h.git(seed, "update-index", "--no-split-index", "--no-untracked-cache", "--no-fsmonitor", "--refresh")
    dirty = status(seed)
    assert not dirty, dirty
    assert h.git(seed, "rev-parse", "--shared-index-path") == ""
    h.btrfs("property", "set", "-ts", seed, "ro", "true")


def snapshot(repo, seed, target, seed_revision, revision, paths, refresh=True):
    h.git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", target, seed_revision)
    marker = (target / ".git").read_bytes()
    assert marker.startswith(b"gitdir: ") and list(target.iterdir()) == [target / ".git"]
    (target / ".git").unlink()
    target.rmdir()
    h.btrfs("subvolume", "snapshot", seed, target)
    assert (target / ".git").read_bytes() == (seed / ".git").read_bytes()
    marker_stage = target / ".fixture-git-pointer"
    marker_stage.write_bytes(marker)
    marker_stage.replace(target / ".git")
    h.git(target, "config", "--worktree", "core.sparseCheckout", "true")
    h.git(target, "config", "--worktree", "core.sparseCheckoutCone", "true")
    info = h.admin_path(target, "info/sparse-checkout")
    info.parent.mkdir(exist_ok=True)
    info.write_bytes(h.admin_path(seed, "info/sparse-checkout").read_bytes())

    index = h.admin_path(target, "index")
    source_index = h.admin_path(seed, "index")
    temp = index.with_suffix(".fixture")
    assert index != source_index and not index.exists()
    source_meta = source_index.stat()
    with source_index.open("rb") as src, temp.open("xb") as dst:
        assert stat.S_ISREG(source_meta.st_mode)
        os.fchmod(dst.fileno(), stat.S_IMODE(source_meta.st_mode))
        fcntl.ioctl(dst, 0x40049409, src.fileno())
    # Git uses the external index mtime for its racy-clean checks.
    os.utime(temp, ns=(source_meta.st_atime_ns, source_meta.st_mtime_ns))
    temp.replace(index)
    h.git(target, "sparse-checkout", "set", "--cone", *paths)
    h.git(target, "switch", "-q", "--detach", revision)


def edit(tree, refs, relative, *, delay, staged, new_mtime):
    prior = relative.stat()
    body = relative.read_bytes()
    if delay:
        time.sleep(1.05)
    with relative.open("r+b") as dst:
        dst.write(bytes([body[0] ^ 1]))
        dst.flush()
        os.fsync(dst.fileno())
    if not new_mtime:
        os.utime(relative, ns=(prior.st_atime_ns, prior.st_mtime_ns))
    if staged:
        h.git(tree, "add", "--", PROBE)
    assert relative.read_bytes() != body
    for sibling in refs:
        assert (sibling / PROBE).read_bytes() == body
        assert status(sibling) == ""
    observed = {}
    for option in (None, "core.trustctime=false", "core.checkStat=minimal",
                   "core.trustctime=true", "core.checkStat=default"):
        observed[option or "default"] = status(tree, option)
    if staged:
        assert h.git(tree, "diff", "--cached", "--name-only", "--", PROBE) == str(PROBE)
    h.git(tree, "restore", "--source=HEAD", "--staged", "--worktree", "--", PROBE)
    assert relative.read_bytes() == body and status(tree) == ""
    return observed


def capacity_sample(repo, seed, commits, arms):
    def settle():
        h.dio.flush(ROOT, True)
        assert h.vm.LIB.umount(os.fsencode(ROOT)) == 0
        h.vm.mount("/dev/vdb", ROOT, "btrfs", 1024)
        values = h.vm.usage()
        return values | {"total": sum(values.values())}

    results = {}
    creators = {"stock": lambda target: h.stock(repo, target, commits["next"], h.BASE_PATHS),
                "indexclone": lambda target: snapshot(repo, seed, target, commits["base"], commits["next"], h.BASE_PATHS),
                "refresh": lambda target: h.snapshot(repo, seed, target, commits["base"], commits["next"], h.BASE_PATHS, True)}
    for name in (*arms, "refresh"):
        before = settle()
        target = ROOT / (name + "-capacity")
        _, create = h.measure(lambda: creators[name](target))
        first, first_status = h.measure(lambda: h.git(target, "status", "--porcelain"))
        assert not first
        after = settle()
        assert h.verify(target, repo, commits["next"], h.BASE_PATHS)
        h.git(repo, "worktree", "remove", target)
        results[name] = {"before": before, "after": after,
                         "increment": {k: after[k] - before[k] for k in before},
                         "create": create, "first_status": first_status}
    return results


def run():
    assert os.getpid() == 1 and Path("/index-clone-vm").exists()
    h.vm.mount("proc", "/proc", "proc")
    h.vm.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        h.vm.mount("devtmpfs", "/dev", "devtmpfs")
    h.vm.mount("/dev/vdb", ROOT, "btrfs", 1024)
    h.HOME.mkdir()
    repo, seed = ROOT / "repo", ROOT / "seed"
    commits = h.setup(repo)
    h.btrfs("subvolume", "create", seed)
    h.stock(repo, seed, commits["base"], h.BASE_PATHS)
    freeze(seed)
    seed_index = h.admin_path(seed, "index")
    expected_index = seed_index.read_bytes()
    options = Path("/proc/cmdline").read_text().split()
    arms = ("indexclone", "stock") if "order=indexclone-first" in options else ("stock", "indexclone")
    output = {"read_only_seed": h.btrfs("property", "get", "-ts", seed, "ro") == "ro=true",
              "git_version": h.git(repo, "--version"), "order": arms, "arms": {}}
    for arm in arms:
        traces = {}
        for name, delay, staged, new_mtime in (
            ("immediate_backdated", False, False, False),
            ("delayed_backdated", True, False, False),
            ("immediate_natural_mtime", False, False, True),
            ("delayed_natural_mtime", True, False, True),
            ("staged_backdated", False, True, False),
        ):
            target = ROOT / (arm + "-" + name)
            builder = (lambda: h.stock(repo, target, commits["next"], h.BASE_PATHS)) if arm == "stock" else (
                lambda: snapshot(repo, seed, target, commits["base"], commits["next"], h.BASE_PATHS))
            _, create = h.measure(builder)
            _, first_status = h.measure(lambda: status(target))
            assert status(target) == ""
            index = h.admin_path(target, "index")
            assert index != seed_index and index.stat().st_ino != seed_index.stat().st_ino
            assert h.git(target, "rev-parse", "--shared-index-path") == ""
            meta = {"seed_file": tuple_for(seed / PROBE), "target_file": tuple_for(target / PROBE),
                    "seed_index": tuple_for(seed_index), "target_index": tuple_for(index)}
            before = h.git(target, "ls-files", "--debug", "--", PROBE)
            probe = edit(target, [repo, seed], target / PROBE, delay=delay, staged=staged, new_mtime=new_mtime)
            assert h.verify(target, repo, commits["next"], h.BASE_PATHS)
            removed = subprocess.run(["/usr/bin/git", "-C", repo, "worktree", "remove", target],
                                     env=h.ENV, capture_output=True, timeout=30)
            assert removed.returncode == 0 and not target.exists()
            assert seed_index.read_bytes() == expected_index
            traces[name] = {"detected": probe, "metadata": meta, "native_index_stat": before,
                            "create": create, "first_status": first_status, "removed": True}
        output["arms"][arm] = traces
    output["regressions"] = [
        (name, opt, old, output["arms"]["indexclone"][name]["detected"][opt])
        for name, stock in output["arms"]["stock"].items()
        for opt, old in stock["detected"].items()
        if old and not output["arms"]["indexclone"][name]["detected"][opt]
    ]
    if "capacity=1" in options:
        output["capacity_sample"] = capacity_sample(repo, seed, commits, arms)
    return output


if __name__ == "__main__":
    try:
        print("RESULT " + h.json.dumps(run()), flush=True)
    except BaseException:
        h.traceback.print_exc()
    finally:
        h.vm.LIB.reboot(0x4321fedc)
