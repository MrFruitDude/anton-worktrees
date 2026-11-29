"""Compare private build outputs, shared Cargo intermediates, and a dependency-only reflink."""
import argparse
import concurrent.futures
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import time

CRATE = "memchr"
VERSION = "2.8.3"
PACKAGE_SHA256 = "cf8baf1c55e62ffcace7a9f06f4bd9cd3f0c4beb022d3b367256b91b87513d98"
SYSTEM_PATH = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

def clone_id(path):
    lib = ctypes.CDLL(None, use_errno=True)
    attrs = struct.pack("=HHIIIII", 5, 0, 0x80000000, 0, 0, 0, 0x1108)
    buf = ctypes.create_string_buffer(128)
    if lib.getattrlist(os.fsencode(path), attrs, buf, len(buf), 0x20):
        return {"errno": ctypes.get_errno()}
    length, _, _, _, _, mask, _, identity, references = struct.unpack_from("=IIIIIIqQI", buf.raw)
    if (length, mask) != (44, 0x1108):
        return {"length": length, "returned_mask": mask}
    return {"id": identity, "references": references}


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
    assert digest(paths[-1]) == PACKAGE_SHA256
    for f in paths:
        target = dest / f.relative_to(source)
        target.parent.mkdir(exist_ok=True,parents=True)
        shutil.copyfile(f,target)

def study(tmp, cargo, registry, policy):
    env = dict(PATH=f'{cargo.parent}:{SYSTEM_PATH}', HOME=str(tmp/'home'), CARGO_HOME=str(tmp/'cargo-home'),
               GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1', LANG='C', LC_ALL='C',
               GIT_AUTHOR_DATE='2000-01-01T00:00:00Z', GIT_COMMITTER_DATE='2000-01-01T00:00:00Z')
    (tmp/'home').mkdir()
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
    summary = {'policy':policy,'prep':{},'clone':{},'checks':{},
               'fixture_commit':output(['git','rev-parse','HEAD'],src,env),
               'lockfile_sha256':digest(src/'Cargo.lock')}
    assert PACKAGE_SHA256 in (src/'Cargo.lock').read_text()
    if policy=='seed':
        summary['prep'], _ = build(src, dict(env,CARGO_BUILD_BUILD_DIR=str(seed)),package=CRATE)
        assert set(summary['prep']['fresh']) == {CRATE}
        (lib,) = (seed / 'debug/deps').glob('libmemchr-*.rlib')
    def build_env(tree):
        return dict(env,CARGO_BUILD_BUILD_DIR=str(dsts[tree]))
    libs = {}
    for tree in (a,b):
        if policy=='seed':
            summary['clone'][tree.name], _ = measure(['/bin/cp','-cRp',seed,dsts[tree]],tmp,env)
        summary[tree.name], libs[tree] = build(tree,build_env(tree))
        assert libs[tree].is_relative_to(dsts[tree]), ("Cargo ignored build.build-dir", libs[tree], dsts[tree])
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
        stream_ids = {name: clone_id(path) for name, path in [('seed',lib), ('a',libs[a]), ('b',libs[b])]}
        summary['checks']['seed_and_checkout_apfs_clone_ids'] = stream_ids
        ids = [entry.get('id',0) for entry in stream_ids.values()]
        summary['checks']['seed_and_checkout_share_apfs_clone_id'] = len(set(ids)) == 1 and ids[0] > 0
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
    checks = summary['checks']
    if policy in ('stock','seed'):
        assert checks['initial_values'] == ['11 1','11 1']
        assert checks['after_concurrent_edits'] == checks['after_b_recheck'] == ['12 1','13 1']
        assert checks['status'] == ['M leaf/src/lib.rs','M leaf/src/lib.rs']
        assert checks['b_runs_after_a_clean'] == checks['b_after_rebuild'] == '13 1'
        assert summary['b_after_clean']['fresh'][CRATE]
        if policy == 'seed':
            assert all(summary[t]['fresh'][CRATE] for t in ('a','b'))
            assert checks['seed_and_checkout_library_hash_match']
            assert checks['seed_and_checkout_library_inodes_distinct']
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
    def metadata(*cmd):
        return subprocess.check_output(cmd,text=True).strip()
    filesystem = metadata('/usr/sbin/diskutil','info',
                          metadata('/bin/df','-P',args.parent).splitlines()[-1].split()[0])
    assert 'APFS' in filesystem
    result={'cargo':metadata(cargo,'-V'), 'rustc':metadata(cargo.with_name('rustc'),'-Vv'),
            'architecture':metadata('/usr/bin/uname','-m'), 'macos':metadata('/usr/bin/sw_vers','-productVersion'),
            'macos_build':metadata('/usr/bin/sw_vers','-buildVersion'), 'filesystem':'APFS',
            'cpu':metadata('/usr/sbin/sysctl','-n','machdep.cpu.brand_string'),
            'git':metadata(shutil.which('git',path=SYSTEM_PATH),'--version'),
            'dependency':f'{CRATE}={VERSION}', 'registry_package_sha256':PACKAGE_SHA256,
            'seed_clone_command':'/bin/cp -cRp', 'runs':[]}
    for policy in args.policies:
        with tempfile.TemporaryDirectory(dir=args.parent.resolve()) as tempdir:
            row=study(Path(tempdir),cargo,args.registry_home,policy)
            result['runs'].append(row)
            args.output.write_text(json.dumps(result,indent=2)+'\n')
            print(policy,row['b']['fresh'],row['checks']['after_concurrent_edits'],flush=True)

if __name__=='__main__':
    main()
