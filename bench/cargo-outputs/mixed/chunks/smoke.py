"""Verify exact byte ranges, corrupted input handling, and destination preservation."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import subprocess
import tempfile

def invoke(tool, *args, ok=True):
    result=subprocess.run([tool,*map(str,args)],capture_output=True)
    assert (result.returncode==0)==ok, result.stderr.decode(errors="replace")
    return result.stdout

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('tool',type=Path);p.add_argument('--scratch',required=True,type=Path);a=p.parse_args()
    with tempfile.TemporaryDirectory(dir=a.scratch) as t:
        root=Path(t); clone=root/'tree';clone.mkdir()
        base=random.Random(20261129).randbytes(90000)
        files={'empty':b'', 'random.rlib':base, 'same.rlib':base, 'shifted.rmeta':b'prefix'+base,
               'text.rmeta':b'cargo worktree\n'*7000}
        def record(b):
            return dict(bytes=len(b),sha256=hashlib.sha256(b).hexdigest())
        inventory=dict(groups=[dict(root=str(clone),files={n:record(b) for n,b in files.items()})])
        census=root/'inventory.json';census.write_text(json.dumps(inventory))
        for n,b in files.items():(clone/n).write_bytes(b)
        for policy in ('whole','fixed','gear'):
            pack=root/policy
            invoke(a.tool,'pack',census,pack,policy,4096)
            report=json.loads(invoke(a.tool,'verify',pack,census))
            assert report['files_verified']==len(files) and report['reads_verified']==1024
            for n,b in files.items():
                for offset,length in ((0,len(b)),(min(4000,len(b)),min(32800,max(0,len(b)-4000))),
                                      (len(b),0)):
                    assert invoke(a.tool,'read',pack,'tree-00/'+n,offset,length)==b[offset:offset+length]
            invoke(a.tool,'read',pack,'tree-00/empty',0,1,ok=False)
            invoke(a.tool,'read',pack,'missing',0,0,ok=False)
            digest=hashlib.sha256(pack.read_bytes()).digest()
            invoke(a.tool,'pack',census,pack,policy,4096,ok=False)
            assert hashlib.sha256(pack.read_bytes()).digest()==digest
            with pack.open('r+b') as f:
                f.seek(27);v=f.read(1);f.seek(27);f.write(bytes([v[0]^1]))
            invoke(a.tool,'verify',pack,census,ok=False)
        (clone/'same.rlib').write_bytes(b'changed')
        missing=root/'failed'
        invoke(a.tool,'pack',census,missing,'gear',4096,ok=False)
        assert not missing.exists()
        print('Three archive policies passed full-file, exact-range, corruption and failed-publication checks.')

if __name__=='__main__':
    main()
