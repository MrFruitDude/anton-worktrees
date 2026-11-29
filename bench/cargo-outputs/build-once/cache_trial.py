"""Compare private build outputs, shared Cargo intermediates, and a dependency-only reflink."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

CRATE = "memchr"
VERSION = "2.8.3"

def output(cmd, cwd, env):
    return subprocess.check_output(cmd, cwd=cwd, env=env, stderr=subprocess.PIPE, text=True).strip()

def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)

def digest(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()

def measure(cmd, cwd, env):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        started = time.monotonic_ns()
        process = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=out, stderr=err)
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        elapsed = (time.monotonic_ns() - started)/1e6
        err.seek(0)
        if process.returncode:
            raise RuntimeError(err.read().decode())
        out.seek(0)
        return ({'wall_ms': round(elapsed, 2), 'cpu_ms': round(1000*(usage.ru_stime+usage.ru_utime), 2),
                 'process_output_blocks': usage.ru_oublock}, out.read())

def build(tree, env, package=None):
    cmd = ['cargo', 'build', '--offline', '--locked', '--message-format=json']
    if package:
        cmd.extend(['-p',package])
    metrics, result = measure(cmd,tree,env)
    units = [r for line in result.splitlines() if (r:=json.loads(line))['reason']=='compiler-artifact']
    metrics['fresh'] = {r['target']['name']:r['fresh'] for r in units}
    (path,) = [Path(name) for r in units if r['target']['name']==CRATE for name in r['filenames'] if name.endswith('.rlib')]
    return metrics, path

def stage_cache(source, dest):
    index, = (source/'registry/index').glob('*/.cache/me/mc/memchr')
    reg = index.parents[3].name
    paths = [index, source/'registry/index'/reg/'config.json', source/'registry/cache'/reg/f'{CRATE}-{VERSION}.crate']
    for f in paths:
        target = dest / f.relative_to(source)
        target.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(f,target)

def study(tmp, cargo, registry, policy):
    env = dict(PATH=f'{cargo.parent}:{os.environ["PATH"]}', HOME=str(tmp/'home'), CARGO_HOME=str(tmp/'cargo-home'),
               GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', LANG='C', LC_ALL='C')
    stage_cache(registry,tmp/'cargo-home')
    src, a, b = (tmp/n for n in ('source','a','b'))
    output(['git','init','-q','-b','main',src],tmp,env)
    write(src/'Cargo.toml','[package]\nname="app"\nversion="0.1.0"\nedition="2021"\n[dependencies]\nmemchr="=2.8.3"\nleaf={path="leaf"}\n')
    write(src/'leaf/Cargo.toml','[package]\nname="leaf"\nversion="0.1.0"\nedition="2021"\n')
    def leaf(tree, number):
        write(tree/'leaf/src/lib.rs',f'pub fn value() -> usize {{ {number} }}\n')
    leaf(src,11)
    write(src/'src/main.rs','fn main(){println!("{} {}",leaf::value(),memchr::memchr(98,b"abc").unwrap());}\n')
    write(src/'.gitignore','/target/\n')
    output(['cargo','generate-lockfile','--offline'],src,env)
    output(['git','add','.'],src,env)
    output(['git','-c','user.name=fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture'],src,env)
    for tree in (a,b):
        output(['git','worktree','add','-q','--detach',tree,'HEAD'],src,env)
    seed = tmp/'seed'
    dsts = {t:(tmp/'shared' if policy=='shared' else t/'target') for t in (a,b)}
    summary = {'policy':policy,'prep':{},'clone':{},'checks':{}}
    if policy=='seed':
        summary['prep'], lib = build(src, dict(env,CARGO_BUILD_BUILD_DIR=str(seed)),package=CRATE)
        assert set(summary['prep']['fresh']) == {CRATE}
    def build_env(tree):
        return dict(env,CARGO_BUILD_BUILD_DIR=str(dsts[tree]))
    libs = {}
    for tree in (a,b):
        if policy=='seed':
            summary['clone'][tree.name], _ = measure(['cp','-a','--reflink=always',seed,dsts[tree]],tmp,env)
        summary[tree.name], libs[tree] = build(tree,build_env(tree))
    def product(t):
        return t/'target/debug/app'
    def values():
        return [output([product(t)],t,env) for t in (a,b)]
    summary['checks']['initial_values'] = values()
    summary['checks']['initial_executable_inodes_distinct'] = not product(a).samefile(product(b))
    summary['checks']['library_inodes_distinct'] = not libs[a].samefile(libs[b])
    if policy=='seed':
        summary['checks']['seed_lib_sha256'] = digest(lib)
        summary['checks']['seed_and_checkout_library_hash_match'] = digest(libs[a])==digest(libs[b])==digest(lib)
        summary['checks']['seed_and_checkout_library_inodes_distinct'] = not lib.samefile(libs[a]) and not lib.samefile(libs[b])
    for t,v in ((a,12),(b,13)):
        leaf(t,v)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        futures = {t:pool.submit(build,t,build_env(t)) for t in (a,b)}
        summary['concurrent_builds'] = {t.name:f.result()[0] for t,f in futures.items()}
    summary['checks']['after_concurrent_edits'] = values()
    summary['b_recheck'], _ = build(b,build_env(b))
    summary['checks']['after_b_recheck'] = values()
    summary['checks']['status'] = [output(['git','status','--porcelain'],t,env) for t in (a,b)]
    output(['cargo','clean','--offline'],a,build_env(a))
    summary['checks']['b_runs_after_a_clean'] = output([product(b)],b,env)
    summary['b_after_clean'], _ = build(b,build_env(b))
    summary['checks']['b_after_rebuild'] = output([product(b)],b,env)
    if policy=='seed':
        assert digest(lib)==summary['checks']['seed_lib_sha256']
    return summary

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--cargo',required=True,type=Path)
    p.add_argument('--registry-home',required=True,type=Path)
    p.add_argument('--parent',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--policies',nargs='+',choices=['stock','shared','seed'],default=['stock','shared','seed','seed','shared','stock'])
    args=p.parse_args()
    cargo=args.cargo.resolve(strict=True)
    result={'cargo':subprocess.check_output([cargo,'-V'],text=True).strip(),'runs':[]}
    for policy in args.policies:
        with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tempdir:
            row=study(Path(tempdir),cargo,args.registry_home,policy)
            result['runs'].append(row)
            args.output.write_text(json.dumps(result,indent=2)+'\n')
            print(policy,row['b']['fresh'],row['checks']['after_concurrent_edits'],flush=True)

if __name__=='__main__':
    main()
