"""Compare native targets and managed current targets in packaged T3."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
CHUNKS = HERE.parents[1]
APP = runpy.run_path(str(HERE.parent / "t3-terminal" / "verify.py"))
QUAL, T3 = APP["QUAL"], APP["T3"]
RUN, DIGEST, RECORD = (QUAL[key] for key in ("run", "digest", "record"))
MOUNT = T3["MOUNT"]
BACKGROUND = CHUNKS / "t3-compiler" / "background"
sys.path.insert(0, str(BACKGROUND))
DIRECT = runpy.run_path(str(BACKGROUND / "verify.py"))["t3_compile"]
ORDER = (("native", "managed"), ("managed", "native")) * 2
TREES = (0, 1, 2, 3)
GAUGES = {"cache_charge", "cache_high_water", "cache_entries"}


def ms(start):
    return (time.monotonic_ns()-start)/1e6


def counter_delta(before, after):
    assert before.keys() == after.keys()
    changes = {key: after[key]-before[key] for key in after.keys()-GAUGES}
    assert all(value >= 0 for value in changes.values()) and changes["decode_errors"] == 0
    return changes


def build_generation(args, root, staging, relative, updated, report):
    base, meta, seed, old = (staging/name for name in ("base.anton","base-meta","seed.side","original-layers"))
    layout = root/"prepare"
    layout.mkdir()
    views = [layout/f"tree-{i:02}" for i in TREES]
    for tree in views:
        (tree/"target").mkdir(parents=True)
    started = time.monotonic_ns()
    with QUAL["lower_mount"](args.mount,base,seed,meta,layout,"prepare") as lower:
        with QUAL["overlays"](views, lower, old):
            library = views[0]/relative
            library.chmod(updated["mode"])
            os.utime(library, ns=(updated["mtime_ns"],)*2)
            assert RECORD(library)==updated
    report["one_time_managed_preparation"]["mount_edit_and_detach_ms"] = ms(started)
    output=staging/"current"
    receipt, close=APP["close"](args,layout,["close",base,seed,old,output,"--base-metadata",meta],output)
    assert close["captured_files"]==1
    report["one_time_managed_preparation"]["close"] = close
    shutil.rmtree(layout)
    return output, Path(receipt["layers"])


@contextmanager
def mounted(args, root, generation, layers, trees, label):
    lower, sock = root/"lower", root/f"{label}.sock"
    lower.mkdir(exist_ok=True)
    started=time.monotonic_ns()
    command=[args.mount,"--generation",generation,lower,sock,"--block-cache","--decode-stats","--no-open"]
    with (root/f"{label}.log").open("wb") as logs:
        child=subprocess.Popen(command, stdout=logs, stderr=logs)
        try:
            deadline=time.monotonic()+15
            while not os.path.ismount(lower):
                if child.poll() is not None or time.monotonic()>=deadline:
                    raise RuntimeError((root/f"{label}.log").read_text().replace(str(root),"<profile>"))
                time.sleep(.005)
            startup=ms(started)
            started=time.monotonic_ns()
            with QUAL["overlays"](trees,lower,layers):
                attach=ms(started)
                assert all(RUN("findmnt","-n","-T",tree/"target","-o","FSTYPE")=="overlay" for tree in trees)
                assert not any(MOUNT.telemetry(sock).values())
                yield sock,dict(fuse_start_ms=startup,overlay_attach_ms=attach)
        finally:
            if os.path.ismount(lower):
                RUN("umount",lower)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    assert child.returncode==0 and not os.path.ismount(lower)
    assert not any(path.is_file() for path in layers.glob("upper-*/**/*"))


@contextmanager
def native(staging, trees, relative, expect):
    archive_parent = staging/"base"
    started=time.monotonic_ns()
    for i,tree in enumerate(trees):
        destination=tree/relative
        destination.parent.mkdir(parents=True)
        RUN("cp","--reflink=never","--preserve=mode,timestamps",archive_parent/f"tree-{i:02}"/relative,destination)
        state=expect[i]
        os.chmod(destination,state["mode"])
        os.utime(destination,ns=(state["mtime_ns"],)*2)
        with destination.open("rb") as file:
            os.fsync(file.fileno())
    setup=ms(started)
    assert all(RUN("findmnt","-n","-T",tree/"target","-o","FSTYPE")=="ext4" for tree in trees)
    yield None,dict(native_copy_and_sync_ms=setup)
    for tree in trees:
        target=tree/"target"
        shutil.rmtree(target)
        target.mkdir()


def snapshot_files(trees, relative, expect):
    inodes=set()
    for i,tree in enumerate(trees):
        path=tree/relative
        m=path.stat()
        inodes.add((m.st_dev,m.st_ino))
        assert RECORD(path)==expect[i]
        assert RUN("git","-C",tree,"branch","--show-current")==f"bench-{i}"
        assert RUN("git","-C",tree,"status","--porcelain=v1","-uall")==""
    assert len(inodes)==len(trees)
    return len(inodes)


def probe(path, amount, expected_hash):
    start=time.monotonic_ns()
    file=path.open("rb",buffering=0)
    opened=time.monotonic_ns()
    with file:
        data=file.read(amount)
        finished=time.monotonic_ns()
    assert len(data)==amount and hashlib.sha256(data).hexdigest()==expected_hash
    return dict(open_us=(opened-start)/1e3,read_us=(finished-opened)/1e3,
                open_and_read_us=(finished-start)/1e3,bytes=amount)


def trial(args, root, arm, order, staging, generation, layers, relative, expect, prefix):
    root.mkdir()
    results=dict(arm=arm,compiles=[],reads={})
    with T3["profile"](args,root,0) as (trees,env,rpc,profile):
        results["profile"]=profile

        def session(label):
            if arm=="managed":
                return mounted(args,root,generation,layers,trees,label)
            return native(staging,trees,relative,expect)

        with session("compiler") as (sock, setup):
            results["compiler_setup"]=setup
            for i in order:
                before=MOUNT.telemetry(sock) if sock else None
                response=DIRECT(args,root,trees[i],relative,rpc|{"threadId":f"fixture-{i}"},env)
                row=dict(tree=i,terminal=response)
                if sock:
                    state=MOUNT.telemetry(sock)
                    row["fuse"]=counter_delta(before,state)
                    assert row["fuse"]["reads"]>0
                    row["cache_charge_bytes"]=state["cache_charge"]
                results["compiles"].append(row)
            results["compiler_distinct_inputs"]=snapshot_files(trees,relative,expect)
        with session("reads") as (sock, setup):
            results["read_probe_setup"]=setup
            for label, amount, hashes in (
                ("first_4k",4096,[prefix]*len(trees)),
                ("full_after_4k",expect[0]["bytes"],[row["sha256"] for row in expect]),
            ):
                rows=[]
                for i in order:
                    before=MOUNT.telemetry(sock) if sock else None
                    row=probe(trees[i]/relative,amount,hashes[i])|{"tree":i}
                    if sock:
                        row["fuse"]=counter_delta(before,MOUNT.telemetry(sock))
                    rows.append(row)
                results["reads"][label]=rows
            results["probe_distinct_inputs"]=snapshot_files(trees,relative,expect)
    return results


def exercise(args, root, report, save):
    staging=root/"staging"
    data=json.loads((staging/"fixture.json").read_text())
    relative, expect=data["relative"],data["attrs"]
    for item in expect:
        item.update(uid=os.geteuid(),gid=os.getegid())
    expect[0].update(mode=0o640,mtime_ns=expect[0]["mtime_ns"]+123)
    with (staging/"base"/"tree-00"/relative).open("rb") as artifact:
        prefix=hashlib.sha256(artifact.read(4096)).hexdigest()
    generation,layers=build_generation(args,root,staging,relative,expect[0],report)
    for i,arms in enumerate(ORDER):
        dirpath=root/f"pair-{i:02}"
        order=TREES[i:]+TREES[:i]
        pair=dict(number=i+1,worktree_order=order,arms=[])
        for arm in arms:
            result=trial(args,dirpath,arm,order,staging,generation,layers,relative,expect,prefix)
            pair["arms"].append(result)
            print(i+1,arm,[round(r["terminal"]["samples"][0]["compiler_shell_ms"],2)
                           for r in result["compiles"]],flush=True)
            shutil.rmtree(dirpath)
        report["pairs"].append(pair)
        save()
    samples=[row["terminal"]["samples"][0] for p in report["pairs"]
             for arm in p["arms"] for row in arm["compiles"]]
    assert len({s["executable_sha256"] for s in samples})==1
    assert all(s["stdout"]=="98\n" for s in samples)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ("writer","packer","mount","t3","rustc","inventory","scratch","output"):
        parser.add_argument("--"+flag,type=Path,required=True)
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for key,value in vars(args).items():
        if isinstance(value,Path):
            setattr(args,key,value.resolve(strict=key!="output"))
    if args.output.exists() and not args.private_root:
        parser.error("choose a new output")
    current=[os.readlink(f"/proc/self/ns/{name}") for name in ("user","mnt","net")]
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    report=(json.loads(args.output.read_text()) if args.private_root else
        dict(state="running", filesystem=RUN("findmnt","-n","-T",args.scratch,"-o","FSTYPE"),
             kernel=os.uname().release,arch=os.uname().machine,one_time_managed_preparation={},pairs=[],
             sha256={key:DIGEST(getattr(args,key)) for key in ("writer","packer","mount","t3","rustc","inventory")},
             runner_sha256=DIGEST(Path(__file__))))
    assert report["filesystem"]=="ext4"

    def save():
        temporary=args.output.with_suffix(".tmp")
        temporary.write_text(json.dumps(report,indent=2)+"\n")
        temporary.replace(args.output)

    if args.private_root:
        assert all(a!=b for a,b in zip(current,os.environ["ANTON_T3_NATIVE_NS"].split(","),strict=True))
        RUN("ip","link","set","lo","up")
        assert [line.split()[0] for line in RUN("ip","-br","link").splitlines()]==["lo"]
        report["loopback_only"]=True
        exercise(args,args.private_root,report,save)
        save()
        return
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="tn-",dir=args.scratch) as directory:
            root=Path(directory)
            staging=root/"staging"
            staging.mkdir()
            started=time.monotonic_ns()
            APP["prepare"](args,staging,report)
            report["one_time_managed_preparation"]["stage_archive_metadata_and_seed_ms"]=ms(started)
            save()
            child=subprocess.run(["unshare","-Urnm","--propagation","private","--",
                                  sys.executable,"-B",*sys.argv,"--private-root",str(root)],
                                 env=os.environ|{"ANTON_T3_NATIVE_NS":",".join(current)},timeout=360)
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
