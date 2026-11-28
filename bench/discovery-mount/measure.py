"""Time Linux root discovery through the installed maintain command."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
import time


def measure(root, state, watch, binary):
    env = dict(HOME=str(root), STRATA_HOME=str(state), PATH="/usr/bin:/bin",
               LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    def call(*args):
        return subprocess.run([binary, *args], env=env, check=True, capture_output=True, timeout=30)
    call("watch",watch)
    start=time.monotonic()
    usage=resource.getrusage(resource.RUSAGE_CHILDREN)
    for count in range(1,80):
        result=call("maintain")
        assert not result.stdout and not result.stderr, (result.stdout,result.stderr)
        data=json.loads((state/"discovery.json").read_text())
        if data["scans"][str(watch)].get("rescan_at"):
            break
    else:
        raise RuntimeError("did not finish discovery")
    cpu=resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(passes=count,wall=time.monotonic()-start,
                cpu=cpu.ru_utime+cpu.ru_stime-usage.ru_utime-usage.ru_stime)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("before","after","scratch","output"):
        p.add_argument("--"+name,type=Path,required=True)
    args=p.parse_args()
    bins={name:getattr(args,name).resolve(strict=True) for name in ("before","after")}
    out=dict(sha256={k:hashlib.sha256(v.read_bytes()).hexdigest() for k,v in bins.items()},
             linux=os.uname().release,mount_count=len(Path("/proc/self/mountinfo").read_text().splitlines()),runs=[])
    assert out["sha256"]["before"] != out["sha256"]["after"], "identical executables"
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve()) as tmp:
        root=Path(tmp)
        watch=root/"trees"
        watch.mkdir()
        for i in range(16):
            bucket=watch/str(i)
            bucket.mkdir()
            for n in range(16):
                (bucket/str(n)).mkdir()
        assert subprocess.check_output(["findmnt","-n","-o","FSTYPE","-T",watch],text=True).strip()=="btrfs"
        for i in range(10):
            for name in (("before","after") if i%2==0 else ("after","before")):
                state=root/("state-"+name+str(i))
                row=measure(root,state,watch,bins[name])
                row.update(pair=i,arm=name)
                out["runs"].append(row)
                args.output.write_text(json.dumps(out,indent=2)+"\n")
                shutil.rmtree(state)
    assert len(out["runs"])==20

if __name__=="__main__":
    main()
