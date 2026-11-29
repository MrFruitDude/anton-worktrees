"""Measure skipping redundant chunk discovery while checking every source byte."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import tempfile

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('baseline','candidate','inventory','scratch','output'):
        p.add_argument('--'+name,required=True,type=Path)
    args=p.parse_args(); rows=[]
    for policy in ('baseline','candidate','candidate','baseline'):
        with tempfile.TemporaryDirectory(dir=args.scratch) as tmp:
            pack=Path(tmp)/'new.pack'
            binary=getattr(args,policy)
            start=resource.getrusage(resource.RUSAGE_CHILDREN)
            result=json.loads(subprocess.check_output([binary,'pack',args.inventory,pack,'gear','4096']))
            stop=resource.getrusage(resource.RUSAGE_CHILDREN)
            with pack.open('rb') as f: digest=hashlib.file_digest(f,'sha256').hexdigest()
            with binary.open('rb') as f: exe=hashlib.file_digest(f,'sha256').hexdigest()
            verification=json.loads(subprocess.check_output([binary,'verify',pack,args.inventory]))
            assert verification['files_verified']==result['files']
            if rows: assert digest==rows[0]['archive_sha256']
            rows.append(dict(policy=policy,binary_sha256=exe,archive_sha256=digest,pack=result,
                             cpu_s=stop.ru_utime+stop.ru_stime-start.ru_utime-start.ru_stime,verify=verification))
            args.output.write_text(json.dumps(dict(state='complete' if len(rows)==4 else 'running',runs=rows),indent=2)+'\n')
            print(policy,result['bytes'],round(result['pack_s'],2),round(rows[-1]['cpu_s'],2),flush=True)

if __name__=='__main__':
    main()
