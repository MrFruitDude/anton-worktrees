"""Test a read-only tmpfs hot lower beneath independent ext4 writable worktrees."""
import argparse
from contextlib import contextmanager, ExitStack
import errno
import hashlib
from itertools import permutations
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
CHUNKS = HERE.parents[2]
PREV = runpy.run_path(str(CHUNKS / "managed-close/t3-native/verify.py"))
APP, QUAL, T3 = (PREV[key] for key in ("APP", "QUAL", "T3"))
RUN, DIGEST, RECORD, DELTA, MS = (PREV[key] for key in ("RUN", "DIGEST", "RECORD", "counter_delta", "ms"))
MOUNT = T3["MOUNT"]
ORDER = tuple(permutations(("native","archive","tmpfs")))
TREES = (0,1,2,3)
COLD = Path("target/release/deps/libcold.rmeta")
STAMP = APP["STAMP"]


def stage(args, root, report):
    tree = json.loads(args.inventory.read_text())["groups"][0]
    files = tree["files"]
    hot, = (name for name in files if name.startswith("target/release/deps/libzerocopy-") and name.endswith(".rlib"))
    _, cold_source = min((row["bytes"], rel) for rel,row in files.items()
                         if rel.startswith("target/release/deps/") and rel.endswith(".rmeta") and row["bytes"]>=65536)
    source = Path(tree["root"])
    records, groups, paths = [], [], []
    for index in TREES:
        physical = root/"base"/f"tree-{index:02}"
        lib = physical/hot
        lib.parent.mkdir(parents=True)
        selected = [(Path(hot), hot)]
        if index==0:
            selected.append((COLD,cold_source))
        group = {}
        for relative,name in selected:
            file=physical/relative
            shutil.copyfile(source/name,file)
            assert DIGEST(file)==files[name]["sha256"]
            file.chmod(0o644)
            os.utime(file,ns=(STAMP+index,)*2)
            group[relative.as_posix()]=files[name]
        records.append(RECORD(lib))
        for depth,directory in enumerate(lib.parent.parents):
            if directory==physical:
                break
            stamp=STAMP+10000+index*101+depth
            os.utime(directory, ns=(stamp,stamp))
        os.utime(lib.parent,ns=(STAMP+12000+index,)*2)
        paths.append(physical)
        groups.append(dict(root=str(physical),files=group))
    inventory=root/"inventory.json"
    inventory.write_text(json.dumps({"groups":groups}))
    archive,meta,seed,layers=(root/name for name in ("base.anton","base-meta","seed.side","original-layers"))
    RUN(args.writer,"create-indexed",inventory,archive)
    packed=json.loads(RUN(args.packer,"capture-base-metadata",archive,meta,*paths))
    assert packed["files"]==5
    layers.mkdir()
    empty=root/"empty.json"
    empty.write_text("[]")
    RUN(args.packer,"pack-metadata",archive,layers,empty,seed)
    plan=dict(relative=hot,attrs=records,cold=RECORD(paths[0]/COLD))
    (root/"private.json").write_text(json.dumps(plan))
    report.update(hot_library_bytes=records[0]["bytes"],hot_library_sha256=records[0]["sha256"],
                  cold_file_bytes=plan["cold"]["bytes"],cold_file_sha256=plan["cold"]["sha256"],
                  archive_sha256=DIGEST(archive))


@contextmanager
def lower(args, root, generation, label):
    base, endpoint=root/"lower", root/f"{label}.sock"
    base.mkdir(exist_ok=True)
    started=time.monotonic_ns()
    with (root/f"{label}.log").open("wb") as logs:
        child=subprocess.Popen([args.mount,"--generation",generation,base,endpoint,
                                "--no-open","--block-cache","--decode-stats"],
                               stdout=logs,stderr=logs)
        try:
            deadline=time.monotonic()+10
            while not os.path.ismount(base):
                if child.poll() is not None or time.monotonic()>=deadline:
                    raise RuntimeError((root/f"{label}.log").read_text().replace(str(root),"<trial>"))
                time.sleep(.005)
            yield base,endpoint,MS(started)
        finally:
            if os.path.ismount(base):
                RUN("umount",base)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
    assert child.returncode==0


def overlays(trees, archive, layers, hot):
    if hot is None:
        return QUAL["overlays"](trees,archive,layers)
    stack=ExitStack()
    try:
        for i,tree in enumerate(trees):
            upper,work=(layers/f"{part}-{i:02}" for part in ("upper","work"))
            src=f"tree-{i:02}/target"
            assert upper.is_dir() and work.is_dir()
            options=f"lowerdir={hot/src}:{archive/src},upperdir={upper},workdir={work},userxattr,index=off"
            RUN("mount","-t","overlay","overlay","-o",options,tree/"target")
            stack.callback(RUN,"umount",tree/"target")
    except BaseException:
        stack.close()
        raise
    return stack


@contextmanager
def hot_lower(args, root, generation, relative, expected, report):
    mutable,frozen=(root/name for name in ("hot-write","hot-read"))
    for path in (mutable,frozen):
        path.mkdir()
    cap=4*expected[0]["bytes"] + (4<<20)
    RUN("mount","-t","tmpfs","-o",f"size={cap},uid=0,gid=0,nosuid,nodev,noexec","tmpfs",mutable)
    try:
        started=time.monotonic_ns()
        with lower(args,root,generation,"hydrate") as (base,sock,mount_ms):
            before=MOUNT.telemetry(sock)
            first=mutable/"tree-00"/relative
            for i in TREES:
                scoped=f"tree-{i:02}"
                destination=mutable/scoped/relative
                destination.parent.mkdir(parents=True)
                shutil.copyfile(base/scoped/relative if i==0 else first,destination)
                wanted=expected[i]
                destination.chmod(wanted["mode"])
                os.utime(destination,ns=(wanted["mtime_ns"],)*2)
                assert RECORD(destination)==wanted
                for path in (destination.parent,destination.parent.parent,mutable/scoped/"target"):
                    stamp=(base/path.relative_to(mutable)).stat()
                    path.chmod(stat.S_IMODE(stamp.st_mode))
                    os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
            receipt=dict(source_fuse=DELTA(before,MOUNT.telemetry(sock)),fuse_start_ms=mount_ms,
                         materialize_including_verification_ms=MS(started)-mount_ms)
        freeze_start=time.monotonic_ns()
        RUN("mount","--bind",mutable,frozen)
        RUN("mount","-o","remount,bind,ro",frozen)
        RUN("umount",mutable)
        receipt["read_only_seal_ms"]=MS(freeze_start)
        assert os.statvfs(frozen).f_flag & os.ST_RDONLY
        try:
            (frozen/"tree-00"/relative).open("r+b").close()
        except OSError as error:
            assert error.errno==errno.EROFS
        else:
            raise AssertionError("tmpfs lower could be written")
        identities=[(frozen/f"tree-{i:02}"/relative).stat() for i in TREES]
        assert len({(item.st_dev,item.st_ino) for item in identities})==4 and all(item.st_nlink==1 for item in identities)
        usage=os.statvfs(frozen)
        receipt.update(tmpfs_limit_bytes=usage.f_blocks*usage.f_frsize,
                       tmpfs_allocated_bytes=(usage.f_blocks-usage.f_bfree)*usage.f_frsize,
                       four_inode_data_bytes=sum(item.st_blocks*512 for item in identities),
                       distinct_hot_inodes=4,read_only=True)
        report["tmpfs_preparation"]=receipt
        yield frozen
    finally:
        for path in (frozen,mutable):
            if os.path.ismount(path):
                RUN("umount",path)


@contextmanager
def native(staging,trees,relative,expected):
    with PREV["native"](staging,trees,relative,expected) as (_,setup):
        started=time.monotonic_ns()
        RUN("cp","--reflink=never","--preserve=mode,timestamps",staging/"base/tree-00"/COLD,trees[0]/COLD)
        with (trees[0]/COLD).open("rb") as file:
            os.fsync(file.fileno())
        for i,tree in enumerate(trees):
            for relative_dir in Path(relative).parents:
                if relative_dir==Path("."):
                    break
                source=(staging/"base"/f"tree-{i:02}"/relative_dir).stat()
                path=tree/relative_dir
                path.chmod(stat.S_IMODE(source.st_mode))
                os.utime(path,ns=(source.st_atime_ns,source.st_mtime_ns))
        yield None,setup|{"cold_file_and_directory_setup_ms":MS(started)}


@contextmanager
def session(args,root,staging,mode,generation,layers,relative,expected,trees,hot,label):
    if mode=="native":
        with native(staging,trees,relative,expected) as state:
            yield state
    else:
        with lower(args,root,generation,label) as (base,sock,wall):
            started=time.monotonic_ns()
            with overlays(trees,base,layers,hot if mode=="tmpfs" else None):
                costs=dict(fuse_start_ms=wall,overlay_attach_ms=MS(started))
                assert not any(MOUNT.telemetry(sock).values())
                yield sock,costs


def exact(staging,trees,relative,expected,cold):
    found=[]
    for i,tree in enumerate(trees):
        file=tree/relative
        assert RECORD(file)==expected[i]
        row=file.stat()
        assert row.st_nlink==1
        found.append((row.st_dev,row.st_ino))
        for directory in Path(relative).parents:
            if directory==Path("."):
                break
            assert QUAL["attrs"](tree/directory)==QUAL["attrs"](staging/"base"/f"tree-{i:02}"/directory)
    assert len(set(found))==4 and RECORD(trees[0]/COLD)==cold
    return dict(distinct_inodes=4,ordinary_link_counts=True,cold_verified=True,parent_directory_attrs=True)


def trial(args,root,staging,mode,order,generation,layers,relative,expected,cold,hot,prefix):
    root.mkdir()
    results=dict(arm=mode,compiles=[],reads={})
    with T3["profile"](args,root,0) as (trees,env,rpc,profile):
        results["profile"]=profile
        def opened(label):
            return session(args,root,staging,mode,generation,layers,relative,expected,trees,hot,label)
        with opened("compiler") as (sock,setup):
            results["compiler_setup"]=setup
            for i in order:
                before=MOUNT.telemetry(sock) if sock else None
                result=PREV["DIRECT"](args,root,trees[i],relative,rpc|{"threadId":f"fixture-{i}"},env)
                row=dict(tree=i,terminal=result)
                if sock:
                    row["fuse"]=DELTA(before,MOUNT.telemetry(sock))
                    if mode=="tmpfs":
                        assert row["fuse"]["bytes"]==0
                results["compiles"].append(row)
            results["compiler_verification"]=exact(staging,trees,relative,expected,cold)
        with opened("reads") as (sock,setup):
            results["read_setup"]=setup
            for label,length,sha in (("first_4k",4096,prefix),("full_after_4k",expected[0]["bytes"],expected[0]["sha256"])):
                entries=[]
                for i in order:
                    before=MOUNT.telemetry(sock) if sock else None
                    row=PREV["probe"](trees[i]/relative,length,sha)|{"tree":i}
                    if sock:
                        row["fuse"]=DELTA(before,MOUNT.telemetry(sock))
                        if mode=="tmpfs":
                            assert row["fuse"]["bytes"]==0
                    entries.append(row)
                results["reads"][label]=entries
            if mode=="tmpfs":
                before=MOUNT.telemetry(sock)
                assert RECORD(trees[0]/COLD)==cold
                delta=DELTA(before,MOUNT.telemetry(sock))
                assert delta["bytes"]>=cold["bytes"]
                results["cold_fallback_fuse"]=delta
            results["probe_verification"]=exact(staging,trees,relative,expected,cold)
        for i,tree in enumerate(trees):
            assert RUN("git","-C",tree,"branch","--show-current")==f"bench-{i}"
            assert RUN("git","-C",tree,"status","--porcelain=v1","--untracked-files=all")==""
        results["clean_git_worktrees"]=4
    return results


def ids(info):
    return (info.st_dev,info.st_ino,info.st_nlink)


def mutate(trees,relative,expected):
    writer=trees[0]/relative
    neighbor=trees[1]/relative
    renamed=writer.with_name("renamed.rlib")
    first=ids(writer.stat())
    with writer.open("rb") as old:
        original=old.read(1)
        with writer.open("r+b") as out:
            out.write(bytes([original[0]^1]))
            out.flush()
            os.fsync(out.fileno())
        changed=ids(writer.stat())
        old.seek(0)
        old_sees_write=old.read(1)!=original
        writer.rename(renamed)
        assert not writer.exists()
        now=ids(renamed.stat())
    assert RECORD(neighbor)==expected[1] and DIGEST(renamed)!=expected[0]["sha256"]
    assert now[2]==1
    return dict(before=first,after_write=changed,after_rename=now,
                open_reader_saw_later_write=old_sees_write,other_worktree_unchanged=True,
                writer_digest=DIGEST(renamed))


def compatibility(args,root,staging,generation,layers,relative,expected,cold,hot):
    root.mkdir()
    observations={}
    for mode in ("native","archive","tmpfs"):
        case=root/mode
        case.mkdir()
        trees=[case/f"tree-{i:02}" for i in TREES]
        for tree in trees:
            (tree/"target").mkdir(parents=True)
        if mode=="archive":
            active=case/"private-control-layers"
            active.mkdir()
        else:
            active=layers
        with session(args,case,staging,mode,generation,active,relative,expected,trees,hot,"mutation"):
            observations[mode]=mutate(trees,relative,expected)
            if mode=="tmpfs":
                for i in TREES:
                    assert RECORD(hot/f"tree-{i:02}"/relative)==expected[i]
                observations[mode]["tmpfs_lower_unchanged"]=True
        if mode=="tmpfs":
            retained=root/"retained"
            proc=subprocess.run([args.packer,"close-next",generation,retained],
                                capture_output=True,text=True,timeout=25,check=True)
            saved=json.loads(proc.stdout)
            original=json.loads((generation/"reopen.json").read_text())
            assert saved["outcome"]=="retained" and saved["layers"]==original["layers"]
            assert saved["checkpoint"]==original["checkpoint"]
            with session(args,case,staging,mode,retained,active,relative,expected,trees,hot,"retained"):
                writer=trees[0]/relative
                assert not writer.exists()
                assert DIGEST(writer.with_name("renamed.rlib"))==observations[mode]["writer_digest"]
                assert RECORD(trees[1]/relative)==expected[1] and RECORD(trees[0]/COLD)==cold
            observations[mode]["retained_rename_reopened_with_tmpfs_still_bound"]=True
    return observations


def exercise(args,root,report,save):
    staging=root/"staging"
    p=json.loads((staging/"private.json").read_text())
    relative,expected,cold=(p[key] for key in ("relative","attrs","cold"))
    for item in [*expected,cold]:
        item.update(uid=os.geteuid(),gid=os.getegid())
    expected[0].update(mode=0o640,mtime_ns=expected[0]["mtime_ns"]+123)
    with (staging/"base/tree-00"/relative).open("rb") as artifact:
        prefix=hashlib.sha256(artifact.read(4096)).hexdigest()
    generation,layers=PREV["build_generation"](args,root,staging,relative,expected[0],report)
    with hot_lower(args,root,generation,relative,expected,report) as hot:
        save()
        for i,modes in enumerate(ORDER):
            order=TREES[i%4:]+TREES[:i%4]
            item=dict(number=i+1,tree_order=order,arms=[])
            for mode in modes:
                profile=root/"trial"
                row=trial(args,profile,staging,mode,order,generation,layers,relative,expected,cold,hot,prefix)
                item["arms"].append(row)
                print(i+1,mode,[round(c["terminal"]["samples"][0]["compiler_shell_ms"],2)
                                for c in row["compiles"]],flush=True)
                shutil.rmtree(profile)
            report["triplets"].append(item)
            save()
        samples=[c["terminal"]["samples"][0] for t in report["triplets"] for a in t["arms"] for c in a["compiles"]]
        assert len({s["executable_sha256"] for s in samples})==1 and all(s["stdout"]=="98\n" for s in samples)
        report["compatibility"]=compatibility(args,root/"compat",staging,generation,layers,relative,expected,cold,hot)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for flag in ("writer","packer","mount","t3","rustc","inventory","scratch","output"):
        parser.add_argument("--"+flag,type=Path,required=True)
    parser.add_argument("--private-root",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    for k,v in vars(args).items():
        if isinstance(v,Path):
            setattr(args,k,v.resolve(strict=k!="output"))
    if args.output.exists() and not args.private_root:
        parser.error("choose a new output")
    namespace=[os.readlink(f"/proc/self/ns/{name}") for name in ("user","mnt","net")]
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull)
    report=(json.loads(args.output.read_text()) if args.private_root else
            dict(state="running",filesystem=RUN("findmnt","-n","-T",args.scratch,"-o","FSTYPE"),
                 kernel=os.uname().release,arch=os.uname().machine,triplets=[],one_time_managed_preparation={},
                 sha256={key:DIGEST(getattr(args,key)) for key in ("writer","packer","mount","t3","rustc","inventory")},
                 runner_sha256=DIGEST(Path(__file__))))
    assert report["filesystem"]=="ext4"

    def save():
        temp=args.output.with_suffix(".tmp")
        temp.write_text(json.dumps(report,indent=2)+"\n")
        temp.replace(args.output)

    if args.private_root:
        assert all(a!=b for a,b in zip(namespace,os.environ["ANTON_HOT_NS"].split(","),strict=True))
        RUN("ip","link","set","lo","up")
        assert [x.split()[0] for x in RUN("ip","-br","link").splitlines()]==["lo"]
        report["loopback_only"]=True
        exercise(args,args.private_root,report,save)
        save()
        return
    save()
    try:
        with tempfile.TemporaryDirectory(prefix="hot-",dir=args.scratch) as directory:
            root=Path(directory)
            staging=root/"staging"
            staging.mkdir()
            started=time.monotonic_ns()
            stage(args,staging,report)
            report["one_time_managed_preparation"]["stage_archive_metadata_and_seed_ms"]=MS(started)
            save()
            child=subprocess.run(["unshare","-Urnm","--propagation","private","--",
                                  sys.executable,"-B",*sys.argv,"--private-root",str(root)],
                                 env=os.environ|{"ANTON_HOT_NS":",".join(namespace)},timeout=450)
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
