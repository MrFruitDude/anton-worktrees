"""Measure remounted Btrfs data and metadata for real Git worktrees inside a private guest."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

import device_io
import guest as counters
import t3_source_corpus as corpus


def measure():
    root = Path("/fixture")
    assert os.getpid() == 1 and Path("/volume-vm").exists()
    counters.mount("proc", "/proc", "proc")
    counters.mount("sysfs", "/sys", "sysfs")
    if not Path("/dev/vdb").exists():
        counters.mount("devtmpfs", "/dev", "devtmpfs")
    args = dict(x.split("=", 1) for x in Path("/proc/cmdline").read_text().split() if "=" in x)
    arm = args["worker"]
    assert args["root"] == "/dev/vda" and arm in {"plain", "zstd"}
    def mount():
        counters.mount("/dev/vdb", root, "btrfs", 1024, b"compress=zstd:3" if arm == "zstd" else None)
    def settle():
        device_io.flush(root, True)
        if counters.LIB.umount(os.fsencode(root)):
            raise RuntimeError("fixture unmount failed")
        mount()
        return counters.usage()

    mount()
    control = counters.counter_control()
    row = dict(arm=arm, variant=args["variant"], pair=int(args["pair"]), control=control, allocation={}, phases={})
    row["allocation"]["empty"] = settle()
    row["mount"] = next(l for l in Path("/proc/mounts").read_text().splitlines() if " /fixture " in l)
    assert ("compress=zstd" in row["mount"]) == (arm=="zstd")
    repo = root / "source"
    state = root / "state"
    env = dict(HOME="/tmp", PATH="/usr/bin:/bin", STRATA_HOME=str(state), LC_ALL="C",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1")
    def cmd(*args):
        return corpus.run(args, env=env).stdout
    def phase(name, action):
        start = counters.sample()
        tick = time.monotonic()
        cpu, _ = counters.cpu()
        value = action()
        device_io.flush(root, True)
        end_cpu, _ = counters.cpu()
        row["phases"][name] = dict(wall=time.monotonic()-tick, guest_cpu=end_cpu-cpu,
                                   io=device_io.delta(start,counters.sample()))
        return value
    phase("catalog", lambda: shutil.copytree("/catalog",root/"catalog",symlinks=True))
    row["allocation"]["catalog"] = settle()
    trees = [repo]
    def checkout():
        cmd("git","clone","--shared","--no-tags","--no-checkout",root/"catalog",repo)
        def git(*args):
            return cmd("git","-C",repo,*args)
        git("update-ref","refs/heads/volume-bench",corpus.REVISION)
        git("symbolic-ref","HEAD","refs/heads/volume-bench")
        git("config","extensions.worktreeConfig","true")
        corpus.sparse_config(repo,env)
        git("checkout","--detach",corpus.REVISION)
        for i,rev in enumerate(corpus.revision_sample(repo,env,12)):
            tree=corpus.worktree_path(root,i)
            git("worktree","add","--detach","--no-checkout",tree,rev)
            corpus.sparse_config(tree,env)
            cmd("git","-C",tree,"checkout","--detach",rev)
            trees.append(tree)
    phase("checkout",checkout)
    row["allocation"]["stock"] = settle()
    def verify():
        manifests=[corpus.manifest(t,env,verify_contents=True) for t in trees]
        assert all(m["content_mismatches"]==0 for m in manifests)
        assert all(not cmd("git","-C",t,"status","--porcelain") for t in trees)
        return [(m["index_manifest_sha256"],m["regular_files"]) for m in manifests]
    before=phase("stock_verify",verify)
    assert sum(n for _,n in before)==78259
    # Reset page cache in this isolated guest before each measured storage pass.
    Path("/proc/sys/vm/drop_caches").write_text("3\n")
    worker = "/usr/bin/worker-" + args["variant"]
    def maintain():
        state.mkdir(mode=0o700)
        cmd(worker,"watch",root)
        for count in range(1,201):
            reports=[json.loads(line) for line in cmd(worker,"maintain").splitlines()]
            if reports and all(not r["limited"] for r in reports):
                return count
        raise RuntimeError("queue did not drain")
    row["passes"]=phase("maintain",maintain)
    row["allocation"]["managed"] = settle()
    queue, = state.rglob("*.sqlite3")
    with sqlite3.connect("file:" + str(queue) + "?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        row["queue"] = dict(version=db.execute("PRAGMA user_version").fetchone()[0],
                            rows=db.execute("SELECT count(*) FROM files").fetchone()[0],
                            logical_bytes=queue.stat().st_size)
    assert row["queue"]["rows"] == 78259
    assert phase("managed_verify",verify)==before
    name=".coderabbit.config.ts"
    peer=(repo/name).read_bytes()
    target=trees[1]/name
    data=target.read_bytes()
    with target.open("r+b") as f:
        f.write(bytes([data[0]^1]))
    assert (repo/name).read_bytes()==peer and cmd("git","-C",trees[1],"status","--porcelain").strip()
    row.update(verified=True, manifests=before)
    return row
