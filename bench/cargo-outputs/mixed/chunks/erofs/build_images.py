"""Stage the pinned manifest as distinct files and pack read-only EROFS images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import time

PIN = "77ff6817be274409d985f1372d412deef408e8f960b25eb5636422a833f99c97"
VARIANTS = (("zstd3-64k",3,65536), ("zstd12-64k",12,65536), ("zstd12-4k",12,4096))


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src,"sha256").hexdigest()


def stage(scratch, manifest):
    start=time.monotonic()
    stage=scratch/"corpus"
    stage.mkdir()
    blobs=scratch/"staging-blobs"
    blobs.mkdir()
    unique=set()
    cl=manifest["groups"]
    entries=[]
    for i,g in enumerate(cl):
        for rel,item in g["files"].items():
            relative=Path(rel)
            assert not relative.is_absolute() and ".." not in relative.parts
            blob=blobs/item["sha256"]
            if item["sha256"] not in unique:
                source=Path(g["root"])/relative
                with os.fdopen(os.open(source,os.O_RDONLY|os.O_NOATIME|os.O_NOFOLLOW),"rb") as src, blob.open("xb") as dest:
                    shutil.copyfileobj(src,dest,1<<20)
                assert digest(blob)==item["sha256"] and blob.stat().st_size==item["bytes"]
                unique.add(item["sha256"])
            target=stage/f"tree-{i:02}"/relative
            target.parent.mkdir(parents=True,exist_ok=True)
            with blob.open("rb") as src,target.open("xb") as dest:
                shutil.copyfileobj(src,dest,1<<20)
            assert target.stat().st_nlink==1 and target.stat().st_size==item["bytes"]
            entries.append({"path":target.relative_to(stage).as_posix(),**item})
    shutil.rmtree(blobs)
    assert len(entries)==1480 and len(unique)==415 and sum(row["bytes"] for row in entries)==2661710220
    (scratch/"expected.json").write_text(json.dumps(entries,separators=(",",":"))+"\n")
    return stage,time.monotonic()-start


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ("inventory","scratch","mkfs","output"):
        p.add_argument("--"+key,type=Path,required=True)
    p.add_argument("--extended",action="store_true",help="also run optional level-12 sizing controls")
    args=p.parse_args()
    assert digest(args.inventory)==PIN
    result=dict(status="RUNNING",inventory_sha256=PIN,tool_sha256=digest(args.mkfs),
                tool_version=subprocess.check_output([args.mkfs,"-V"],text=True,stderr=subprocess.STDOUT).strip(),runs=[])
    stage_path,seconds=stage(args.scratch,json.loads(args.inventory.read_text()))
    result.update(stage_seconds=seconds,files=1480,unique_files=415,logical_bytes=2661710220)
    print("staged 1480 distinct files",flush=True)
    for label,level,cluster in (VARIANTS if args.extended else VARIANTS[:1]):
        image=args.scratch/f"{label}.erofs"
        flags=["-T0","--all-root","--workers=1",f"-zzstd,level={level}",f"-C{cluster}","-Ededupe,fragments"]
        start=time.monotonic()
        before=resource.getrusage(resource.RUSAGE_CHILDREN)
        proc=subprocess.run([args.mkfs,*flags,image,stage_path],capture_output=True,text=True,timeout=600)
        after=resource.getrusage(resource.RUSAGE_CHILDREN)
        args.output.with_name(label+".log").write_text(proc.stdout+proc.stderr)
        if proc.returncode:
            raise RuntimeError(proc.stderr)
        with image.open("rb") as f:
            os.fsync(f.fileno())
        info=image.stat()
        row=dict(label=label,flags=flags,bytes=info.st_size,allocated_bytes=info.st_blocks*512,
                 prepare_s=time.monotonic()-start,cpu_s=(after.ru_utime+after.ru_stime)-(before.ru_utime+before.ru_stime),
                 image_sha256=digest(image))
        result["runs"].append(row)
        args.output.write_text(json.dumps(result,indent=2)+"\n")
        print(label,row["bytes"],row["prepare_s"],flush=True)
    result["status"]="COMPLETE"
    args.output.write_text(json.dumps(result,indent=2)+"\n")


if __name__=="__main__":
    main()
