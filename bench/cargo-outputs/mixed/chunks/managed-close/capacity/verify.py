"""Measure ext4 allocation for native files and two managed retention policies."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
APP = runpy.run_path(str(HERE.parent / "t3-terminal" / "verify.py"))
QUAL = APP["QUAL"]
run, record, digest, attrs = (QUAL[key] for key in ("run", "record", "digest", "attrs"))
BLOCK_UNIT = 512
COUNT = APP["FILE_COUNT"]


def role(relative, mode, policy):
    if policy == "native":
        return "native_artifact_files" if stat.S_ISREG(mode) else "directories"
    parts = relative.parts
    if stat.S_ISDIR(mode):
        if any(part.startswith("work-") for part in parts):
            return "overlay_work_directories"
        if any(part.startswith("upper-") for part in parts):
            return "overlay_upper_directories"
        return "other_directories"
    if relative.name == "base.anton":
        return "base_archive"
    if relative.name == "base-meta":
        return "base_metadata"
    if relative.name in ("checkpoint", "seed.side"):
        return "checkpoint_sidecars"
    if relative.name in ("reopen.json", "reopen.sha256"):
        return "generation_receipts"
    if any(part.startswith("upper-") for part in parts):
        return ("rollback_native_upper_files" if parts[0] in ("original-layers", "generation-1")
                else "active_native_upper_files")
    raise ValueError("unexpected on-disk file in the measured store")


def durable_stat(path):
    info = path.lstat()
    delim = os.O_DIRECTORY if stat.S_ISDIR(info.st_mode) else 0
    assert stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | delim)
    try:
        os.fsync(fd)
        return os.fstat(fd)
    finally:
        os.close(fd)


def allocated(root, policy, hidden=None):
    """Count allocated inode blocks once and substitute physical mountpoint stats."""
    hidden = hidden or {}
    groups = defaultdict(lambda: dict(allocated_bytes=0, logical_file_bytes=0, inodes=0))
    stack = [root]
    seen = set()
    aliases = 0
    while stack:
        path = stack.pop()
        if path in hidden:
            assert os.path.ismount(path)
            info = hidden[path]
        else:
            info = durable_stat(path)
            if stat.S_ISDIR(info.st_mode):
                stack.extend(path.iterdir())
        identity = (info.st_dev, info.st_ino)
        if identity in seen:
            aliases += 1
            continue
        seen.add(identity)
        row = groups[role(path.relative_to(root), info.st_mode, policy)]
        row["allocated_bytes"] += info.st_blocks*BLOCK_UNIT
        row["logical_file_bytes"] += info.st_size if stat.S_ISREG(info.st_mode) else 0
        row["inodes"] += 1
    parts = dict(sorted(groups.items()))
    return dict(allocated_bytes=sum(row["allocated_bytes"] for row in parts.values()),
                logical_file_bytes=sum(row["logical_file_bytes"] for row in parts.values()),
                hardlink_aliases_counted_once=aliases, breakdown=parts)


def edit(path, item):
    new = item["new"]
    with path.open("r+b") as stream:
        header = stream.read(68)
        assert header[:8] == b"!<arch>\n" and header[66:68] == b"`\n"
        stream.seek(16)
        stream.write(item["timestamp"].encode().ljust(12))
        stream.flush()
        os.fsync(stream.fileno())
    path.chmod(new["mode"])
    os.utime(path, ns=(new["mtime_ns"],)*2)
    assert record(path) == new


@contextmanager
def lower(args, home, managed, label, generation=None):
    path, endpoint = managed/"lower", home/f"{label}.sock"
    if generation is None:
        attach = [managed/"base.anton",managed/"seed.side",path,endpoint,
                  "--base-metadata",managed/"base-meta"]
    else:
        attach = ["--generation",generation,path,endpoint]
    with (home/f"{label}.log").open("wb") as logs:
        child = subprocess.Popen([args.mount,*attach,"--no-open"],stdout=logs,stderr=logs)
        try:
            deadline = time.monotonic()+10
            while not os.path.ismount(path):
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError((home/f"{label}.log").read_text().replace(str(home),"<fixture>"))
                time.sleep(.005)
            assert os.statvfs(path).f_flag & os.ST_RDONLY
            yield path
        finally:
            if os.path.ismount(path):
                run("umount",path)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    assert child.returncode == 0 and not os.path.ismount(path)


def verify_view(trees, fused, relative, results, lower_results=None):
    for i, tree in enumerate(trees):
        assert record(tree/relative) == results[i]
        if lower_results is not None:
            assert record(fused/f"tree-{i:02}"/relative) == lower_results[i]


def receipt(args, home, command, output, outcome):
    response = subprocess.run([args.packer,*command],capture_output=True,text=True,timeout=45)
    if response.returncode:
        raise RuntimeError(response.stderr.replace(str(home),"<fixture>"))
    encoded = (output/"reopen.json").read_bytes()
    detail = json.loads(encoded)
    assert json.loads(response.stdout) == detail and detail["outcome"] == outcome
    assert hashlib.sha256(encoded).digest() == (output/"reopen.sha256").read_bytes()
    return detail


def baseline(trees, staging, relative, changes, final):
    for i, tree in enumerate(trees):
        source = staging/"base"/f"tree-{i:02}"/relative
        output = tree/relative
        output.parent.mkdir(parents=True)
        run("cp","--reflink=never","--preserve=mode,timestamps",source,output)
        if i < len(changes):
            edit(output,changes[i])
        assert record(output) == final[i]


def exercise(args, home, report):
    staging, native, managed = (home/name for name in ("source","native","managed"))
    plan = json.loads((staging/"fixture.json").read_text())
    relative, initial, changes = (plan[key] for key in ("relative","attrs","edits"))
    for item in [*initial,*(change["new"] for change in changes)]:
        item.update(uid=os.geteuid(),gid=os.getegid())
    assert len(initial)==COUNT and len(changes)==2
    first = [changes[0]["new"],*initial[1:]]
    final = [changes[0]["new"],changes[1]["new"],*initial[2:]]
    native_trees = [native/f"tree-{i:02}" for i in range(COUNT)]
    baseline(native_trees,staging,relative,changes,final)
    report["stock_native"] = allocated(native,"native")
    assert report["stock_native"]["hardlink_aliases_counted_once"]==0
    assert report["stock_native"]["breakdown"]["native_artifact_files"]["inodes"]==COUNT

    managed.mkdir()
    for name in ("base.anton","base-meta","seed.side","original-layers"):
        (staging/name).rename(managed/name)
    trees=[managed/f"tree-{i:02}" for i in range(COUNT)]
    for tree in trees:
        (tree/"target").mkdir(parents=True)
    (managed/"lower").mkdir()
    hidden={path:durable_stat(path) for path in [managed/"lower",*(t/"target" for t in trees)]}
    orig=managed/"original-layers"
    g1,g2=managed/"generation-1",managed/"generation-2"
    with lower(args,home,managed,"seed") as base:
        with QUAL["overlays"](trees,base,orig):
            verify_view(trees,base,relative,initial,initial)
            edit(trees[0]/relative,changes[0])
            verify_view(trees,base,relative,first,initial)
    r1=receipt(args,home,["close",managed/"base.anton",managed/"seed.side",orig,g1,
                          "--base-metadata",managed/"base-meta"],g1,"checkpointed")
    assert r1["capture"]["files"]==1
    checkpoint_one_bytes=Path(r1["checkpoint"]).stat().st_size
    l1=Path(r1["layers"])
    with lower(args,home,managed,"generation-one",g1) as base:
        with QUAL["overlays"](trees,base,l1):
            verify_view(trees,base,relative,first,first)
            edit(trees[1]/relative,changes[1])
            verify_view(trees,base,relative,final,first)
    r2=receipt(args,home,["close-next",g1,g2],g2,"checkpointed")
    assert r2["capture"]["files"]==1
    l2=Path(r2["layers"])
    with lower(args,home,managed,"retain",g2) as base:
        with QUAL["overlays"](trees,base,l2):
            verify_view(trees,base,relative,final,final)
            report["all_retained_mounted"] = allocated(managed,"managed",hidden)
    retained=report["all_retained_mounted"]["breakdown"]
    assert retained["rollback_native_upper_files"]["inodes"]==2
    assert retained["generation_receipts"]["inodes"]==4 and retained["checkpoint_sidecars"]["inodes"]==3

    with lower(args,home,managed,"older-native-rollback") as base:
        with QUAL["overlays"](trees,base,orig):
            verify_view(trees,base,relative,first,initial)
    with lower(args,home,managed,"first-receipt-rollback",g1) as base:
        with QUAL["overlays"](trees,base,l1):
            verify_view(trees,base,relative,final,first)
    report["rollback_restarted_and_hashes_verified"] = dict(seed_plus_native=COUNT,
                                                            first_generation_plus_native=COUNT)

    shutil.rmtree(orig)
    shutil.rmtree(g1)
    (managed/"seed.side").unlink()
    with lower(args,home,managed,"latest-only",g2) as base:
        with QUAL["overlays"](trees,base,l2):
            verify_view(trees,base,relative,final,final)
            report["current_only_mounted"] = allocated(managed,"managed",hidden)
            previous=report["current_only_mounted"]["breakdown"]
            assert "rollback_native_upper_files" not in previous
            assert previous["generation_receipts"]["inodes"]==2 and previous["checkpoint_sidecars"]["inodes"]==1
            sample=trees[-1]/Path(relative).parent/"extra.bin"
            data=(b"native hardlink control\n"*300)[:4096]
            sample.write_bytes(data)
            peer=sample.with_name("extra-alias.bin")
            os.link(sample,peer)

    fallback=managed/"fallback"
    rf=receipt(args,home,["close-next",g2,fallback],fallback,"retained")
    assert rf["checkpoint"]==r2["checkpoint"] and rf["layers"]==r2["layers"]
    with lower(args,home,managed,"fallback",fallback) as base:
        with QUAL["overlays"](trees,base,l2):
            verify_view(trees,base,relative,final,final)
            assert sample.read_bytes()==peer.read_bytes()==data
            one,two=sample.stat(),peer.stat()
            assert (one.st_dev,one.st_ino,one.st_nlink)==(two.st_dev,two.st_ino,2)
            report["fallback_mounted"] = allocated(managed,"managed",hidden)
    result=report["fallback_mounted"]
    assert result["hardlink_aliases_counted_once"]==1 and result["breakdown"]["active_native_upper_files"]["inodes"]==1
    assert report["current_only_mounted"]["allocated_bytes"]<report["all_retained_mounted"]["allocated_bytes"]
    report.update(mounted_content_records_verified_per_policy=COUNT,
                  verified_digests=dict(
                      stock_and_current=[row["sha256"] for row in final],
                      initial_rollback_lower=[row["sha256"] for row in initial],
                      initial_rollback_merged=[row["sha256"] for row in first],
                      first_generation_rollback_lower=[row["sha256"] for row in first],
                      first_generation_rollback_merged=[row["sha256"] for row in final],
                      fallback_hardlink_payload=hashlib.sha256(data).hexdigest()),
                  checkpoints=dict(first_bytes=checkpoint_one_bytes,
                                   current_bytes=Path(r2["checkpoint"]).stat().st_size),
                  retirement_performed_in_disposable_copy=True, fallback_receipt_reused_inputs=True)
    assert not any(os.path.ismount(path) for path in hidden)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ("writer","packer","mount","inventory","scratch","output"):
        parser.add_argument("--"+key,type=Path,required=True)
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for key,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,key,value.resolve(strict=key!="output"))
    if args.output.exists() and args.private_root is None:
        parser.error("choose a new output")
    current=[os.readlink(f"/proc/self/ns/{kind}") for kind in ("user","mnt","net")]
    report=(json.loads(args.output.read_text()) if args.private_root else
            dict(state="running",kernel=os.uname().release,architecture=os.uname().machine,
                 filesystem=run("findmnt","-T",args.scratch,"-n","-o","FSTYPE"),
                 allocation_method="st_blocks times 512, unique device and inode",
                 tool_sha256={key:digest(getattr(args,key)) for key in ("writer","packer","mount","inventory")},
                 runner_sha256=digest(Path(__file__))))
    assert report["filesystem"]=="ext4"

    def save():
        temp=args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(report,indent=2)+"\n")
        temp.replace(args.output)

    if args.private_root:
        assert all(a!=b for a,b in zip(current,os.environ["ANTON_CAPACITY_NS"].split(","),strict=True))
        exercise(args,args.private_root,report)
        save()
        return
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="gc-",dir=args.scratch) as directory:
            root=Path(directory)
            staging=root/"source"
            staging.mkdir()
            APP["prepare"](args,staging,report)
            save()
            child=subprocess.run(["unshare","-Urnm","--propagation","private","--",
                                  sys.executable,"-B",*sys.argv,"--private-root",str(root)],
                                 env=os.environ|{"ANTON_CAPACITY_NS":",".join(current)},timeout=120)
            report=json.loads(args.output.read_text())
            child.check_returncode()
        report.update(state="complete",scratch_removed=not root.exists())
        save()
    except BaseException as error:
        report.update(state="failed",error_type=type(error).__name__)
        save()
        raise


if __name__=="__main__":
    main()
