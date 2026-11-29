"""Exercise the large Rust library from the worktree inventory across private targets."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
from cache_trial import digest, measure, output, write

DEPS = {'zerocopy','zerocopy-derive','proc-macro2','quote','syn','unicode-ident'}
NAME = 'zerocopy'
VERSION = '0.8.66'

def registry_files(home, destination, locked):
    cache, = (home/'registry/cache').glob('index.crates.io-*')
    index = home/'registry/index'/cache.name
    files=[index/'config.json']
    for row in locked['package']:
        name = row['name']
        if name not in DEPS: continue
        record=('3/'+name[0] if len(name)==3 else name[:2]+'/'+name[2:4])+'/'+name
        path=cache/f'{name}-{row["version"]}.crate'
        assert digest(path)==row['checksum']
        files.extend([path,index/'.cache'/record])
    for path in files:
        target=destination/path.relative_to(home)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,target)

def build(tree,env,profile,only=False):
    cmd=['cargo','build','--offline','--locked','--message-format=json']
    if only: cmd+=['-p',NAME]
    if profile=='release':cmd.append('--release')
    duration,stdout=measure(cmd,tree,env)
    steps=[d for line in stdout.splitlines() if (d:=json.loads(line))['reason']=='compiler-artifact']
    candidates=[(r,Path(f)) for r in steps if r['target']['kind']==['lib'] and r['target']['name']==NAME
                for f in r['filenames'] if f.endswith('.rlib')]
    (r,library),=candidates
    duration.update(dependency_fresh=r['fresh'],units=[dict(name=u['target']['name'],kind=u['target']['kind'],fresh=u['fresh'])
                                                      for u in steps])
    return duration,library

def trial(tmp,cargo,home,locked,profile,seeded,wrapper=None):
    env=dict(PATH=str(cargo.parent)+':'+os.environ['PATH'],HOME=str(tmp/'home'),CARGO_HOME=str(tmp/'registry'),
             GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null',LANG='C',LC_ALL='C')
    if wrapper:
        env.update(wrapper)
    registry_files(home,tmp/'registry',locked)
    source=tmp/'source'
    output(['git','init','-q','-b','main',source],tmp,env)
    write(source/'Cargo.toml',f'[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n[dependencies]\n{NAME}="={VERSION}"\n')
    def code(tree,value):
        write(tree/'src/main.rs',f'use zerocopy::IntoBytes; fn main() {{ println!("{{}} {{}}", {value}, [98u8,99].as_bytes()[0]); }}\n')
    code(source,11)
    write(source/'.gitignore','/target/\n')
    output(['cargo','generate-lockfile','--offline'],source,env)
    assert any(r['name']==NAME and r.get('checksum')=='cba8a86aee14fc8cc6c208af60854b3d4ab7185a9a369a12c648faa2716ff42a'
               for r in tomllib.loads((source/'Cargo.lock').read_text())['package'])
    output(['git','add','.'],source,env)
    output(['git','-c','user.name=test','-c','user.email=test@example.invalid','commit','-qm','fixture'],source,env)
    trees=[tmp/n for n in ('a','b')]
    for t in trees: output(['git','worktree','add','-q','--detach',t,'HEAD'],source,env)
    seed=tmp/'seed'
    row=dict(profile=profile,policy='seed' if seeded else 'stock',prep=None,clones=[],initial=[])
    if seeded:
        row['prep'],_ = build(source,dict(env,CARGO_BUILD_BUILD_DIR=str(seed)),profile,only=True)
    libraries=[]
    for t in trees:
        if seeded:
            clone,_=measure(['cp','-a','--reflink=always',seed,t/'target'],tmp,env)
            row['clones'].append(clone)
        stats,lib=build(t,env,profile)
        row['initial'].append(stats)
        libraries.append(lib)
        assert output([t/'target'/profile/'app'],t,env)=='11 98'
    row['rlib_sizes']=[p.stat().st_size for p in libraries]
    row['rlib_hashes']=[digest(p) for p in libraries]
    assert not libraries[0].samefile(libraries[1])
    for t,v in zip(trees,(12,13)): code(t,v)
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(build,t,env,profile) for t in trees]
        row['edit_builds']=[f.result()[0] for f in futures]
    row['opposite_values']=[output([t/'target'/profile/'app'],t,env) for t in trees]
    assert row['opposite_values']==['12 98','13 98']
    output(['cargo','clean','--offline'],trees[0],env)
    row['survivor_fresh']=build(trees[1],env,profile)[0]
    assert output([trees[1]/'target'/profile/'app'],trees[1],env)=='13 98'
    return row

def main():
    p=argparse.ArgumentParser()
    for name in ('cargo','registry-home','lock','parent','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--profiles',nargs='+',choices=['debug','release'],default=['debug','release'])
    a=p.parse_args()
    cargo=a.cargo.resolve(strict=True)
    out=dict(cargo=subprocess.check_output([cargo,'-V'],text=True).strip(),runs=[])
    for profile in a.profiles:
        for seeded in (False,True,True,False):
            with tempfile.TemporaryDirectory(dir=a.parent.resolve()) as folder:
                row=trial(Path(folder),cargo,a.registry_home,tomllib.loads(a.lock.read_text()),profile,seeded)
            out['runs'].append(row)
            a.output.write_text(json.dumps(out,indent=2)+'\n')
            print(profile,row['policy'],[(s['wall_ms'],s['dependency_fresh']) for s in row['initial']],flush=True)

if __name__=='__main__':main()
