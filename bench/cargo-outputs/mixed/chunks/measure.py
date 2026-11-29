"""Compare offline archive policies on an existing mixed Rust artifact inventory."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import tempfile
import time

def run(args):
    lap = time.monotonic()
    limits = resource.getrusage(resource.RUSAGE_CHILDREN)
    cmd = subprocess.run(args, check=True, capture_output=True, text=True)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(**json.loads(cmd.stdout), cpu_s=after.ru_utime+after.ru_stime-limits.ru_utime-limits.ru_stime,
                process_s=time.monotonic()-lap, cumulative_children_peak_rss_kib=after.ru_maxrss)

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('tool','inventory','scratch','output'):
        parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    data=json.loads(args.inventory.read_text())
    records=[f for t in data['groups'] for f in t['files'].values()]
    report=dict(state='RUNNING', files=len(records),logical=sum(f['bytes'] for f in records),
                unique=len({f['sha256'] for f in records}),
                inventory_sha256=hashlib.file_digest(args.inventory.open('rb'),'sha256').hexdigest(),
                rust_binary_sha256=hashlib.file_digest(args.tool.open('rb'),'sha256').hexdigest(),runs=[])
    with tempfile.TemporaryDirectory(dir=args.scratch) as temp:
        for policy,size in [('whole',16384),('fixed',16384),('gear',16384),('gear',4096),('gear',65536)]:
            out=Path(temp)/'pack'
            record=dict(policy=policy,target=size)
            record['pack']=run([args.tool,'pack',args.inventory,out,policy,str(size)])
            assert record['pack']['bytes']==out.stat().st_size
            record['verify']=run([args.tool,'verify',out,args.inventory])
            assert record['verify']['files_verified']==len(records)
            out.unlink()
            report['runs'].append(record)
            args.output.write_text(json.dumps(report,indent=2)+'\n')
            print(policy,size,record['pack']['bytes'],record['verify']['packed_read'],flush=True)
    report['state']='COMPLETE'
    args.output.write_text(json.dumps(report,indent=2)+'\n')

if __name__=='__main__':
    main()
