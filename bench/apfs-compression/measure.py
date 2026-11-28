"""Run the prepared-seed comparison on disposable macOS APFS images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import stat
import sys
import tarfile
import tempfile
import time

# Use the image and device-counter helpers already qualified on this Mac.
sys.path.append(str(Path(__file__).resolve().parents[1]/'apfs-pages'))
from bench import GIT, Image, run
from pages import Probe

def timed(task):
    def clock():
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        itself = time.process_time()
        return time.perf_counter(), children.ru_utime + children.ru_stime + itself
    a,b = clock()
    value = task()
    c,d = clock()
    return value, dict(wall_ms=1000*(c-a),cpu_ms=1000*(d-b))

def checksum(root, paths):
    digest = hashlib.sha256()
    for name in paths:
        data=(root/name).read_bytes()
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()

def trial(folder, mode, binary, payload):
    image = Image(folder)
    probe = Probe()
    row = dict(arm=mode, usage={}, phases={}, creates=[], status=[],reads=[])
    try:
        image.attach()
        root = image.mount
        (root/'.metadata_never_index').touch()
        (root/'.fseventsd').mkdir(exist_ok=True)
        (root/'.fseventsd/no_log').touch()
        probe.control(root)
        row['counter_control']=probe.control_data
        row['usage']['empty']=image.sample()
        repo=root/'source'
        state=root/'state'
        home=folder/'home'
        home.mkdir()
        trace=folder/'trace'
        env=dict(HOME=str(home),PATH='/usr/bin:/bin:/usr/sbin:/sbin',LANG='C',LC_ALL='C',
                 GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',
                 STRATA_HOME=str(state),STRATA_TRACE=str(trace))
        if mode == 'compressed':
            env['ANTON_LAB_COMPRESS_SEED']='1'
        def cmd(*args): return run(*args,env=env)
        cmd(GIT,'init','-qb','main',repo)
        with tarfile.open(payload) as archive:
            paths=[]
            for member in archive:
                name=Path(member.name)
                assert member.isfile() and not name.is_absolute() and '..' not in name.parts
                dest=repo/name
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(archive.extractfile(member).read())
                dest.chmod(member.mode)
                paths.append(name)
        paths.sort()
        assert len(paths)==256
        (repo/'link').symlink_to(paths[0])
        (repo/'random.bin').write_bytes(hashlib.shake_256(b'Anton incompressible control').digest(1<<20))
        paths+= [Path('random.bin')]
        (repo/paths[0]).chmod(0o755)
        row['logical_bytes']=sum((repo/p).stat().st_size for p in paths)
        expected=checksum(repo,paths)
        cmd(GIT,'-C',repo,'add','.')
        cmd(GIT,'-C',repo,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')
        cmd(GIT,'-C',repo,'repack','-adq')
        row['usage']['source']=image.sample()
        if mode!='stock':
            def warm():
                cmd(binary,'register',repo)
                assert json.loads(cmd(binary,'warm').strip())['warm']
            start=probe.counters(root)
            _,row['phases']['warm']=timed(warm)
            row['phases']['warm']['io']=probe.delta(start,probe.counters(root))
            seed,=state.glob('seeds/*/rust-v1/*/*/tree')
            row['compressed_seed_files']=sum(bool((seed/p).stat().st_flags & 32) for p in paths)
        row['usage']['ready']=image.sample()
        if mode=='compressed':
            assert row['compressed_seed_files']>200, row
        start=probe.counters(root)
        dirs=[]
        for i in range(4):
            dest=root/f'w{i}'
            args=('-C',repo,'-c','checkout.workers=0','worktree','add','--detach',dest,'HEAD')
            _,creation=timed(lambda:cmd(*((GIT,) if mode=='stock' else (binary,'dispatch',GIT)),*args))
            clean,timing=timed(lambda:cmd(GIT,'-C',dest,'status','--porcelain'))
            assert not clean
            row['creates'].append(creation)
            row['status'].append(timing)
            dirs.append(dest)
        row['phases']['create_and_status_io']=probe.delta(start,probe.counters(root))
        row['seed_hits']=trace.read_text().splitlines().count('seed-hit') if trace.exists() else 0
        assert row['seed_hits']==(0 if mode=='stock' else 4),row
        row['compressed_checkout_files']=[sum(bool((d/p).stat().st_flags & 32) for p in paths) for d in dirs]
        assert row['compressed_checkout_files']==[row.get('compressed_seed_files',0)]*4,row
        row['usage']['four']=image.sample()
        start=probe.counters(root)
        for _ in range(5):
            observed,timing=timed(lambda: checksum(dirs[0],paths))
            assert observed==expected
            row['reads'].append(timing)
        row['phases']['reads_io']=probe.delta(start,probe.counters(root))
        for dest in dirs:
            assert checksum(dest,paths)==expected and (dest/'link').readlink()==paths[0]
            assert stat.S_IMODE((dest/paths[0]).stat().st_mode)==0o755
        original=(repo/paths[0]).read_bytes()
        with (dirs[0]/paths[0]).open('r+b') as file: file.write(bytes([original[0]^1]))
        assert cmd(GIT,'-C',dirs[0],'status','--porcelain').strip()
        assert (repo/paths[0]).read_bytes()==original
        assert all((d/paths[0]).read_bytes()==original for d in dirs[1:])
        if mode!='stock': assert (seed/paths[0]).read_bytes()==original
        row.update(content_sha256=expected, verified=True)
        return row
    finally:
        image.detach()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('binary','fixture','output'):
        p.add_argument('--'+name,type=Path,required=True)
    args=p.parse_args()
    output=dict(platform=platform.platform(),binary_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
                git=run(GIT,'--version').decode().strip(),runs=[])
    for pair, modes in enumerate([('stock','plain','compressed'),('compressed','plain','stock')]):
        for mode in modes:
            with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as tmp:
                row=trial(Path(tmp),mode,args.binary.resolve(),args.fixture.resolve())
            row['pair']=pair
            output['runs'].append(row)
            args.output.write_text(json.dumps(output,indent=2)+'\n')
            print(mode,row['usage'],row['compressed_checkout_files'],flush=True)

if __name__=='__main__': main()
