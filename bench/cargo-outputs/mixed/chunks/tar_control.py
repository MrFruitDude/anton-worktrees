"""Verify stock streaming tar and zstd against a captured mixed-files inventory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import tarfile
import tempfile
import time

def cpu():
    a=resource.getrusage(resource.RUSAGE_SELF); b=resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime+a.ru_stime+b.ru_utime+b.ru_stime

def trial(files, mode, output):
    start=time.monotonic(); usage=cpu()
    flags=['--long=27'] if mode=='long' else []
    with output.open('xb') as target:
        with subprocess.Popen(['zstd','--single-thread','-q','-3',*flags,'-c'],stdin=subprocess.PIPE,stdout=target) as z:
            try:
                with tarfile.open(fileobj=z.stdin, mode='w|',format=tarfile.PAX_FORMAT) as archive:
                    for name,src,item in files:
                        with os.fdopen(os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NOATIME),'rb') as stream:
                            header=tarfile.TarInfo(name);header.size=item['bytes']
                            archive.addfile(header,stream)
            finally:
                z.stdin.close()
            assert z.wait()==0
        target.flush();os.fsync(target)
    pack_wall=time.monotonic()-start;pack_cpu=cpu()-usage
    start=time.monotonic()
    count=0
    with subprocess.Popen(['zstd','-q','-dc',*flags,output],stdout=subprocess.PIPE) as z:
        with tarfile.open(fileobj=z.stdout,mode='r|') as archive:
            for member in archive:
                name,_,item=files[count];assert member.name==name and member.size==item['bytes']
                assert hashlib.file_digest(archive.extractfile(member),'sha256').hexdigest()==item['sha256']
                count+=1
        while z.stdout.read(1<<20):pass
        assert z.wait()==0 and count==len(files)
    return dict(mode=mode,bytes=output.stat().st_size,files_verified=count,pack_s=pack_wall,
                pack_cpu_s=pack_cpu,verify_s=time.monotonic()-start)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('inventory','scratch','output'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args();inv=json.loads(a.inventory.read_text())
    files=[(f'tree-{i:02}/{rel}',Path(t['root'])/rel,row)
           for i,t in enumerate(inv['groups']) for rel,row in sorted(t['files'].items())]
    report=dict(state='RUNNING',zstd=subprocess.check_output(['zstd','--version'],text=True).strip(),runs=[])
    with tempfile.TemporaryDirectory(dir=a.scratch) as d:
        for mode in ('default','long'):
            out=Path(d)/'control.tar.zst';report['runs'].append(trial(files,mode,out));out.unlink()
            a.output.write_text(json.dumps(report,indent=2)+'\n')
            print(mode,report['runs'][-1],flush=True)
    report['state']='COMPLETE';a.output.write_text(json.dumps(report,indent=2)+'\n')
