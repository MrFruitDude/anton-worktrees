"""Measure whole-inventory archives, complete decode, and verified 4 KiB reads."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import time

VARIANTS = (
    ("gear4-12-dict", 4096, 12, 114688, False),
    ("gear4-12-dict-delta", 4096, 12, 114688, True),
)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(args):
    start = time.monotonic()
    old = resource.getrusage(resource.RUSAGE_CHILDREN)
    p = subprocess.run(args, capture_output=True, text=True, timeout=600)
    new = resource.getrusage(resource.RUSAGE_CHILDREN)
    if p.returncode:
        raise RuntimeError(p.stderr)
    return dict(**json.loads(p.stdout), cpu_s=new.ru_utime+new.ru_stime-old.ru_utime-old.ru_stime,
                process_s=time.monotonic()-start, cumulative_peak_rss_kib=new.ru_maxrss)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tool","inventory","scratch","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--cases",nargs="+",choices=[v[0] for v in VARIANTS])
    parser.add_argument("--expect-reference-corpus", action="store_true",
                        help="Require the inventory hash, count and size from the original run")
    args=parser.parse_args()
    corpus=json.loads(args.inventory.read_text())
    files=[f for g in corpus["groups"] for f in g["files"].values()]
    result=dict(state="RUNNING", tool_sha256=digest(args.tool), inventory_sha256=digest(args.inventory),
                files=len(files), unique_files=len({f["sha256"] for f in files}),
                logical_bytes=sum(f["bytes"] for f in files),
                zstd_library=subprocess.check_output(["pkg-config","--modversion","libzstd"],text=True).strip(),
                runs=[])
    if args.expect_reference_corpus:
        assert result["inventory_sha256"] == "77ff6817be274409d985f1372d412deef408e8f960b25eb5636422a833f99c97"
        assert result["files"] == 1480 and result["logical_bytes"] == 2661710220
    def save():
        args.output.write_text(json.dumps(result,indent=2)+"\n")
    save()
    for name,target,level,dictionary,delta in VARIANTS:
        if args.cases and name not in args.cases:
            continue
        bundle=args.scratch/f"{name}.pack"
        pack=run([args.tool,"pack",args.inventory,bundle,"gear",str(target),str(level),str(dictionary),str(delta).lower()])
        assert pack["bytes"]==bundle.stat().st_size and pack["files"]==len(files)
        case=dict(case=name,target=target,archive_sha256=digest(bundle),pack=pack)
        result["runs"].append(case)
        save()
        print(name,"packed",pack["bytes"],pack["cpu_s"],flush=True)
        verify=run([args.tool,"verify",bundle,args.inventory])
        assert verify["files_verified"]==pack["files"] and verify["reads_verified"]==1024
        case["verify"]=verify
        bundle.unlink()
        save()
        print(name,"verified",verify["packed_read"],verify["packed_advised_cold_read"],flush=True)
    result["state"]="COMPLETE"
    save()


if __name__=="__main__":
    main()
