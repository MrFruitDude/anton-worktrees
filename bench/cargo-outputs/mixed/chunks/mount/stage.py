"""Prepare a small deterministic real fixture and invoke the unchanged packer."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ("inventory","packer","scratch","output"):
        p.add_argument("--"+arg, required=True,type=Path)
    p.add_argument("--groups",nargs="+",type=int,default=[0,1,5,10])
    a=p.parse_args()
    i=json.loads(a.inventory.read_text())
    wanted = a.groups
    groups=[]
    count=0
    logical=0
    for ordinal,index in enumerate(wanted):
        current=i["groups"][index]
        original=Path(current["root"])
        target=a.scratch/"native"/f"tree-{ordinal:02}"
        rows=sorted(current["files"].items())
        buckets={}
        for rel,row in rows:
            profile=rel.split("/")[1]
            buckets.setdefault((profile,Path(rel).suffix), []).append((rel,row))
        chosen={}
        for key,entries in sorted(buckets.items()):
            ordered=sorted(entries,key=lambda e:e[1]["bytes"])
            for at in (0,len(ordered)//4,len(ordered)//2,3*len(ordered)//4,len(ordered)-1):
                rel,row=ordered[at]
                if row["bytes"] <= 16 << 20:
                    chosen[rel]=row
            common=[(rel,row) for rel,row in entries if "zerocopy" in rel and row["bytes"] <= 16<<20]
            chosen.update(common)
        for rel,row in chosen.items():
            dst=target/rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(original/rel,os.O_RDONLY|os.O_NOATIME|os.O_NOFOLLOW),"rb") as src,dst.open("xb") as f:
                shutil.copyfileobj(src,f,1<<20)
            with dst.open("rb") as f:
                assert hashlib.file_digest(f,"sha256").hexdigest()==row["sha256"]
            logical+=row["bytes"]
        groups.append({"root":str(target),"files":chosen})
        count+=len(chosen)
    manifest=a.scratch/"manifest.json"
    manifest.write_text(json.dumps({"groups":groups},indent=2)+"\n")
    archive=a.scratch/"fixture.anton"
    command=[a.packer,"pack",manifest,archive,"gear","4096","12","114688","true"]
    report=json.loads(subprocess.check_output(command,text=True))
    assert report["files"]==count and report["logical"]==logical and report["delta_chunks"]>0
    assert archive.stat().st_size==report["bytes"]
    with archive.open("rb") as f:
        report["archive_sha256"]=hashlib.file_digest(f,"sha256").hexdigest()
    report["source_group_ordinals"]=wanted
    a.output.write_text(json.dumps(report,indent=2)+"\n")
    print(report,flush=True)


if __name__=="__main__":
    main()
