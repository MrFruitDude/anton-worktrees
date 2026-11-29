"""Replay the known overlay edit set, checkpoint while stopped, then restore offline."""
import argparse
from collections import defaultdict
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import struct
import subprocess
import sys
import tempfile
import time

BASE="419168624b10e02220c74ae2b9e3a16ccd1b0590c1e04c6162aba5bab427e7f8"
INVENTORY="77ff6817be274409d985f1372d412deef408e8f960b25eb5636422a833f99c97"
EDIT_DIGEST="ce856fe7d9e133ddfd8e27c3a95412465b93e1e8587fe12e139e6a7c48e53757"


def digest(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NOATIME)
    with os.fdopen(fd,"rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


def allocation(path):
    if not path.exists():
        return dict(allocated_bytes=0,regular_bytes=0,regular_files=0)
    files = [path,*path.rglob("*")] if path.is_dir() else [path]
    stats = [f.lstat() for f in files]
    return dict(allocated_bytes=sum(s.st_blocks*512 for s in stats),
                regular_bytes=sum(f.stat().st_size for f in files if f.is_file()),
                regular_files=sum(f.is_file() for f in files))


def tool(*cmd,negative=None):
    start=time.monotonic()
    before=resource.getrusage(resource.RUSAGE_CHILDREN)
    res=subprocess.run(cmd,text=True,capture_output=True,timeout=160)
    after=resource.getrusage(resource.RUSAGE_CHILDREN)
    if negative:
        assert res.returncode and negative in res.stderr, res.stderr
        return negative
    if res.returncode:
        raise RuntimeError(res.stderr)
    return json.loads(res.stdout)|dict(process_s=time.monotonic()-start,
        cpu_s=after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime)


def property_controls(tool_path,base,side,layers,expected,root):
    raw=bytearray(side.read_bytes())
    controls={}
    for name,problem in (("checksum","sidecar checksum"),("base","wrong base digest"),("bounds","invalid span bounds")):
        changed=raw.copy()
        if name=="checksum":
            changed[-1]^=1
        elif name=="base":
            changed[8]^=1
        else:
            struct.pack_into("<Q",changed,92,2**48)
        if name!="checksum":
            changed[-32:]=hashlib.sha256(changed[:-32]).digest()
        output=root/f"negative-{name}.checkpoint"
        output.write_bytes(changed)
        controls[name]=tool(tool_path,"verify-restore",base,output,layers,expected,root/f"invalid-{name}",
                            negative=problem)
        assert not (root/f"invalid-{name}").exists()
    return controls


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("inventory","archive","mount-binary","checkpoint-tool","capacity-harness","scratch","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--archive-sha256",default=BASE)
    parser.add_argument("--checkpoint-mount-binary",type=Path)
    a=parser.parse_args()
    for key,val in vars(a).items():
        if isinstance(val,Path):
            setattr(a,key,val.resolve())
    ns=os.readlink("/proc/self/ns/mnt")
    previous=os.environ.get("ANTON_CHECKPOINT_MNT")
    if not previous:
        os.execvpe("unshare",["unshare","-Urnm","--",sys.executable,"-B",*sys.argv],
                   dict(os.environ,ANTON_CHECKPOINT_MNT=ns))
    assert previous!=ns
    os.environ.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL="/dev/null",
                      GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",GIT_COMMITTER_DATE="2026-01-01T00:00:00Z")
    sys.path.insert(0,str(a.capacity_harness.parent))
    import compare
    assert digest(a.inventory)==INVENTORY and digest(a.archive)==a.archive_sha256
    original_stat=a.archive.stat()
    inventory=json.loads(a.inventory.read_text())
    rows=[]
    by_content=defaultdict(list)
    for i,g in enumerate(inventory["groups"]):
        for rel,row in sorted(g["files"].items()):
            record=(i,rel,row,None)
            rows.append(record)
            by_content[(rel,row["sha256"])].append(record)
    repeated=[v[0] for v in by_content.values() if len(v)>1]
    per_tree=[next(r for r in rows if r[0]==i and len(by_content[(r[1],r[2]["sha256"])])>1)
              for i in range(len(inventory["groups"]))]
    assert len(rows)==1480 and len(repeated)==154 and len(per_tree)==12
    result=dict(status="RUNNING",archive_sha256=a.archive_sha256,inventory_sha256=INVENTORY,
                edited_path_manifest_sha256=EDIT_DIGEST,tool_sha256=digest(a.checkpoint_tool),
                mount_sha256=digest(a.mount_binary),comparison_harness_sha256=digest(a.capacity_harness),
                kernel=os.uname().release,source_read_only=True,files=1480,worktrees=12)
    def save():
        a.output.write_text(json.dumps(result,indent=2)+"\n")
    save()
    with tempfile.TemporaryDirectory(prefix="replay-",dir=a.scratch) as tmp:
        root=Path(tmp)
        store=root/"store"
        layers=store/"layers"
        lower=root/"lower"
        for path in (store,layers,lower):
            path.mkdir()
        archive=store/"artifacts.pack"
        with os.fdopen(os.open(a.archive,os.O_RDONLY|os.O_NOFOLLOW|os.O_NOATIME),"rb") as src,archive.open("xb") as dst:
            shutil.copyfileobj(src,dst,1<<20)
        assert digest(archive)==a.archive_sha256
        trees=compare.make_trees(store,inventory["groups"])
        result["pristine_btrfs"]=compare.capacity(store,root)
        child=subprocess.Popen([a.mount_binary,archive,lower,root/"stats.sock","--no-open"],
                               stdout=subprocess.DEVNULL)
        edits={}
        try:
            until=time.monotonic()+15
            while not os.path.ismount(lower):
                assert child.poll() is None and time.monotonic()<until,"FUSE startup"
                time.sleep(.02)
            with compare.connect(layers,trees,lower):
                started=time.monotonic()
                compare.mutate([*per_tree,*repeated],trees,edits)
                result["edit_s"]=time.monotonic()-started
                assert len(edits)==165
                signature=hashlib.sha256(json.dumps(sorted((i,p,d) for (i,p),d in edits.items())).encode()).hexdigest()
                assert signature==EDIT_DIGEST
                result["verified_mounted_artifacts"]=compare.verify(rows,trees,edits)
        finally:
            if os.path.ismount(lower):
                compare.command("umount",lower)
            elif child.poll() is None:
                child.terminate()
            child.wait(timeout=10)
        assert child.poll() is not None and not os.path.ismount(lower)
        assert all(not os.path.ismount(t/"target") for t in trees)
        result["fuse_and_overlays_stopped_before_checkpoint"]=True
        expected = [dict(path=f"tree-{i:02}/{rel}",before=rec["sha256"],after=edits[(i,rel)],bytes=rec["bytes"])
                    for i,rel,rec,_ in rows if (i,rel) in edits]
        index=root/"expected.json"
        index.write_text(json.dumps(expected)+"\n")
        full=root/"restored"
        side=store/"checkpoint.antu"
        result["native_staging_after_copy_up"]=allocation(layers)
        result["pre_checkpoint_btrfs"]=compare.capacity(store,root)
        result["pre_checkpoint_ext4_store"]=allocation(store)
        print("verified 165 copy-ups; creating checkpoint",flush=True)
        result["checkpoint"]=tool(a.checkpoint_tool,"pack",a.archive,layers,index,side)
        assert result["checkpoint"]["stored_changed_bytes"]==165
        result["checkpoint"]["sha256"]=digest(side)
        result["checkpoint"]["ext4"]=allocation(side)
        result["native_plus_sidecar_btrfs"]=compare.capacity(store,root)
        result["native_plus_sidecar_ext4_store"]=allocation(store)
        result["verification"]=tool(a.checkpoint_tool,"verify-restore",a.archive,side,layers,index,full)
        assert result["verification"]["edited_files_restored"]==165 and result["verification"]["files_verified"]==1480
        result["corruption_controls"]=property_controls(a.checkpoint_tool,a.archive,side,layers,index,root)
        result["parallel_native_restoration_ext4"]=allocation(full)
        result["peak_observed_ext4_store_and_restoration"]=allocation(store)["allocated_bytes"]+allocation(full)["allocated_bytes"]
        shutil.rmtree(full)
        shutil.rmtree(layers)
        assert not layers.exists()
        result["checkpoint_only_btrfs"]=compare.capacity(store,root)
        result["checkpoint_only_ext4_store"]=allocation(store)
        result["retired_native_staging"]=allocation(layers)
        if a.checkpoint_mount_binary:
            import mount_replay
            print("mounting 12 overlays on the checkpoint-aware lower",flush=True)
            result["checkpoint_mount_binary_sha256"]=digest(a.checkpoint_mount_binary)
            result["checkpoint_remount"]=mount_replay.exercise(
                compare,a.checkpoint_mount_binary,archive,side,lower,layers,store,trees,rows,edits,root,allocation)
            save()
        result["base_plus_sidecar_only_restore"]=tool(a.checkpoint_tool,"restore",a.archive,side,full)
        assert result["base_plus_sidecar_only_restore"]["files"]==165
        assert all(digest(full/rec["path"])==rec["after"] for rec in expected)
        result["restored_native_staging"]=allocation(full)
        result["base_unchanged"]=digest(a.archive)==a.archive_sha256 and digest(archive)==a.archive_sha256
        st=a.archive.stat()
        assert result["base_unchanged"] and (st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size)==(
            original_stat.st_ino,original_stat.st_mtime_ns,original_stat.st_ctime_ns,original_stat.st_size)
        result["status"]="COMPLETE"
        save()
    print("complete",flush=True)


if __name__=="__main__":
    main()
