"""Time APFS clone primitives into an already registered directory, on public tracked data."""
import argparse,ctypes,hashlib,json,os,random,shutil,stat,subprocess,tempfile,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
lib=ctypes.CDLL(None,use_errno=True)
def clone(pair):
    src,dst=pair
    if lib.clonefile(os.fsencode(src),os.fsencode(dst),1):
        raise OSError(ctypes.get_errno(),"clonefile")
def manifest(root):
    items={}
    for p in root.rglob('*'):
        name=p.relative_to(root).as_posix()
        if name=='.git':continue
        s=p.lstat()
        if stat.S_ISLNK(s.st_mode):data=os.fsencode(os.readlink(p))
        elif stat.S_ISREG(s.st_mode):data=hashlib.sha256(p.read_bytes()).digest()
        else:data=b''
        items[name]=(s.st_mode,s.st_flags,data)
    return items
def run(arm,src,dst):
    if arm=='root-and-move':
        stage=dst.parent/'clone'
        clone((src,stage))
        for p in stage.iterdir():p.rename(dst/p.name)
        stage.rmdir()
        return
    depth=2 if arm=='frontier-2x4' else 1
    def pairs(source,target,level):
        for p in source.iterdir():
            if level<depth and not p.is_symlink() and p.is_dir():
                d=target/p.name
                d.mkdir(mode=stat.S_IMODE(p.stat().st_mode))
                yield from pairs(p,d,level+1)
            else:yield p,target/p.name
    tasks=list(pairs(src,dst,1))
    if arm=='serial-top':
        for pair in tasks:clone(pair)
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(clone,tasks))
def main():
    args=argparse.ArgumentParser()
    args.add_argument('bundle',type=Path);args.add_argument('output',type=Path)
    a=args.parse_args()
    with tempfile.TemporaryDirectory() as t:
        root=Path(t);repo=root/'repo';src=root/'files';src.mkdir()
        def git(*v):
            return subprocess.check_output(['/opt/homebrew/bin/git',*map(str,v)],env={**os.environ,'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null'})
        git('clone','-qb','main',a.bundle,repo)
        git('-C',repo,'checkout-index','--all','--prefix='+str(src)+'/')
        tree=git('-C',repo,'rev-parse','HEAD^{tree}').decode().strip()
        assert tree=='b9fd7825cf27b09c946322d8f54d52884813154b'
        expected=manifest(src);files=sum(stat.S_ISREG(v[0]) for v in expected.values())
        assert files==6001
        arms=['serial-top','parallel-top','frontier-2x4','root-and-move']
        rows=[]
        rng=random.Random(432);rng.shuffle(arms)
        for i in range(8):
            order=arms[i%4:]+arms[:i%4]
            if i>=4:order=order[::-1]
            for arm in order:
                dst=root/'published';dst.mkdir();mark=dst/'.git';mark.write_bytes(b'private fixture marker')
                start=time.perf_counter_ns();run(arm,src,dst);ms=(time.perf_counter_ns()-start)/1e6
                assert mark.read_bytes()==b'private fixture marker' and manifest(dst)==expected
                rows.append(dict(block=i,arm=arm,ms=ms));shutil.rmtree(dst)
        p=src/'fixture-dir';p.mkdir();subprocess.run(['/usr/bin/xattr','-w','com.anton.test','directory-metadata',p],check=True)
        (p/'outside-link').symlink_to('../absent');metadata={}
        for arm in arms:
            dst=root/'check';dst.mkdir();run(arm,src,dst)
            q=dst/'fixture-dir'
            metadata[arm]={'xattr': 'com.anton.test' in subprocess.check_output(['/usr/bin/xattr',q],text=True).splitlines(),'symlink':os.readlink(q/'outside-link')=='../absent'}
            shutil.rmtree(dst)
        a.output.write_text(json.dumps(dict(tree=tree,files=files,metadata=metadata,samples=rows),indent=2)+'\n')
if __name__=='__main__':main()
