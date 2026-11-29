"""Check byte parity and fingerprint invalidation against repeated native Cargo builds."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from cache_trial import digest, output, stage_cache, write

def build(work, env, package=None):
    cmd=['cargo','build','--locked','--offline','--message-format=json']
    if package: cmd.extend(['-p',package])
    rows=[json.loads(line) for line in output(cmd,work,env).splitlines()]
    compiled=[r for r in rows if r['reason']=='compiler-artifact']
    files={Path(f).suffix or 'executable': Path(f) for r in compiled for f in r['filenames']
           if r['target']['name'] in ('app','memchr')}
    return dict(fresh={r['target']['name']:r['fresh'] for r in compiled},
                hashes={kind:digest(p) for kind,p in files.items()})

def run(tmp,cargo,registry):
    env=dict(PATH=str(cargo.parent)+':'+os.environ['PATH'], HOME=str(tmp/'home'),
             CARGO_HOME=str(tmp/'cargo-home'),GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',
             LC_ALL='C',LANG='C')
    stage_cache(registry,tmp/'cargo-home')
    donor,tree,seed=(tmp/k for k in ('source','work','seed'))
    output(['git','init','-q','-b','main',donor],tmp,env)
    manifest='[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nmemchr="=2.8.3"\n'
    write(donor/'Cargo.toml',manifest)
    write(donor/'src/main.rs','fn main(){ println!("{} {}",memchr::memchr(98,b"abc").unwrap(),cfg!(trial_changed)); }\n')
    write(donor/'.gitignore','/target/\n')
    output(['cargo','generate-lockfile','--offline'],donor,env)
    output(['git','add','.'],donor,env)
    output(['git','-c','user.name=fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture'],donor,env)
    output(['git','worktree','add','-q','--detach',tree,'HEAD'],donor,env)
    prep=build(donor,dict(env,CARGO_BUILD_BUILD_DIR=str(seed)),'memchr')
    assert set(prep['fresh'])=={'memchr'}
    locks=(tree/'Cargo.lock').read_text()
    records=[]
    for policy in ('stock','stock','seed'):
        out=tree/'target'
        if out.exists():
            shutil.rmtree(out)
        write(tree/'Cargo.toml',manifest)
        write(tree/'Cargo.lock',locks)
        if policy=='seed':
            output(['cp','-a','--reflink=always',seed,out],tmp,env)
        rows=[]
        def check(name,local,expect):
            compiled=build(tree,local)
            value=output([out/'debug/app'],tree,local)
            assert value==expect,(name,value,expect)
            rows.append(dict(case=name,value=value,**compiled))
        check('first',env,'1 false')
        check('repeat',env,'1 false')
        write(tree/'Cargo.toml',manifest.replace('memchr="=2.8.3"','memchr={version="=2.8.3",default-features=false}'))
        check('changed_features',env,'1 false')
        check('changed_rustflags',dict(env,RUSTFLAGS='--cfg trial_changed'),'1 true')
        write(tree/'patch/Cargo.toml','[package]\nname="memchr"\nversion="2.8.3"\nedition="2021"\n')
        write(tree/'patch/src/lib.rs','pub fn memchr(_: u8,_: &[u8]) -> Option<usize>{Some(77)}\n')
        write(tree/'Cargo.toml',manifest+'\n[patch.crates-io]\nmemchr={path="patch"}\n')
        output(['cargo','generate-lockfile','--offline'],tree,env)
        check('registry_replaced',env,'77 false')
        records.append(dict(policy=policy,rows=rows))
    for a,b in zip(records[0]['rows'],records[1]['rows']):
        a['byte_repeat']=a['hashes']==b['hashes']
    for a,b in zip(records[1]['rows'],records[2]['rows']):
        b['matches_second_stock']={k:(a['hashes'][k]==h) for k,h in b['hashes'].items()}
    return dict(cargo=output(['cargo','-V'],tree,env),rustc=output(['rustc','-V'],tree,env),prep=prep,runs=records)
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('cargo','registry-home','parent','output'): parser.add_argument('--'+name,type=Path,required=True)
    a=parser.parse_args()
    with tempfile.TemporaryDirectory(dir=a.parent.resolve()) as tmp:
        r=run(Path(tmp),a.cargo.resolve(strict=True),a.registry_home)
    a.output.write_text(json.dumps(r,indent=2)+'\n')
    print([(row['case'],row['fresh'],row['matches_second_stock']) for row in r['runs'][-1]['rows']])
