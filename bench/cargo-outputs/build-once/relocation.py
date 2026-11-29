"""Compare a build-script dependency that records its actual Cargo output directory."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from cache_trial import output, write

def vendored_package(tmp):
    files={
        "Cargo.toml": '[package]\nname="siteprobe"\nversion="1.0.0"\nedition="2021"\n',
        "src/lib.rs": 'pub fn site() -> &\'static str { include_str!(concat!(env!("OUT_DIR"),"/site")) }\n',
        "build.rs": '''fn main() {
    let dest = std::env::var("OUT_DIR").unwrap();
    std::fs::write(std::path::Path::new(&dest).join("site"), &dest).unwrap();
    println!("cargo:rerun-if-changed=build.rs");
}
''',
    }
    package=tmp/'vendor/siteprobe-1.0.0'
    packed=io.BytesIO()
    with tarfile.open(fileobj=packed,mode='w:gz') as tar:
        for name,value in files.items():
            write(package/name,value)
            tar.add(package/name,arcname='siteprobe-1.0.0/'+name)
    sums={k:hashlib.sha256(v.encode()).hexdigest() for k,v in files.items()}
    write(package/'.cargo-checksum.json',json.dumps({'files':sums,'package':hashlib.sha256(packed.getvalue()).hexdigest()}))
    write(tmp/'cargo-home/config.toml','[source.crates-io]\nreplace-with="fixture"\n[source.fixture]\ndirectory='+json.dumps(str(tmp/'vendor'))+'\n')

def run(tmp,cargo):
    env=dict(PATH=str(cargo.parent)+':'+os.environ['PATH'], HOME=str(tmp/'home'),CARGO_HOME=str(tmp/'cargo-home'),
             GIT_CONFIG_GLOBAL='/dev/null',GIT_CONFIG_NOSYSTEM='1',LANG='C',LC_ALL='C')
    vendored_package(tmp)
    source,seed=tmp/'source',tmp/'seed'
    output(['git','init','-q','-b','main',source],tmp,env)
    write(source/'Cargo.toml','[package]\nname="consumer"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nsiteprobe="=1.0.0"\n')
    write(source/'src/main.rs','fn main(){println!("{}",siteprobe::site());}\n')
    output(['cargo','generate-lockfile','--offline'],source,env)
    output(['git','add','.'],source,env)
    output(['git','-c','user.name=test','-c','user.email=test@example.invalid','commit','-qm','fixture'],source,env)
    def build(cwd,environment,extra):
        rows=[json.loads(line) for line in output(['cargo','build','--locked','--offline','--message-format=json',*extra],cwd,environment).splitlines()]
        return [{'name':r['target']['name'],'kind':r['target']['kind'],'fresh':r['fresh']} for r in rows if r['reason']=='compiler-artifact']
    prep=build(source,dict(env,CARGO_BUILD_BUILD_DIR=str(seed)),['-p','siteprobe'])
    results=[]
    metadata=json.loads(output(['cargo','metadata','--offline','--locked','--format-version','1'],source,env))
    pkg, = [p for p in metadata['packages'] if p['name']=='siteprobe']
    has_build_script=any('custom-build' in t['kind'] for t in pkg['targets'])
    assert has_build_script
    for arm in ('baseline','candidate','fallback'):
        path=tmp/arm
        output(['git','worktree','add','-q','--detach',path,'HEAD'],source,env)
        if arm=='candidate' or (arm=='fallback' and not has_build_script):
            output(['cp','-a','--reflink=always',seed,path/'target'],tmp,env)
        units=build(path,env,[])
        site=output([path/'target/debug/consumer'],path,env)
        results.append(dict(arm=arm,store_is_private_target=Path(site).is_relative_to(path/'target'),
                            store_is_seed=Path(site).is_relative_to(seed),embedded_output=site.replace(str(tmp),'<fixture>'),units=units))
    assert results[0]['store_is_private_target'] and results[1]['store_is_seed'] and results[2]['store_is_private_target']
    return dict(cargo=output(['cargo','-V'],tmp,env),custom_build=has_build_script,prep=prep,results=results)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('cargo','parent','output'):p.add_argument('--'+k,type=Path,required=True)
    args=p.parse_args()
    with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as d:
        result=run(Path(d),args.cargo.resolve())
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result['results']))
