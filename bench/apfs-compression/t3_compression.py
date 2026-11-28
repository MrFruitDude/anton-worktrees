"""Change the representation of only the private cache in a disposable T3 profile."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import subprocess
import tempfile
from types import SimpleNamespace
from measure import Image
from pages import Probe
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "results/checkout-macos-rc2/harness/t3"))
from t3_builtin_cache import trial

def prepare(path, archive):
    env = dict(HOME=str(path.parent),PATH='/usr/bin:/bin',LANG='C',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL='/dev/null')
    def call(*args): subprocess.run(args,env=env,check=True,capture_output=True)
    call('/usr/bin/git','init','-qb','main',path)
    call('/usr/bin/tar','-xzf',archive,'-C',path)
    (path/'random.bin').write_bytes(hashlib.shake_256(b'Anton incompressible control').digest(1<<20))
    first=sorted(path.rglob('*.ts'))[0]
    first.chmod(0o755)
    (path/'link').symlink_to(first.relative_to(path))
    call('/usr/bin/git','-C',path,'add','.')
    call('/usr/bin/git','-C',path,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture')

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('fixture','t3','output'):
        parser.add_argument('--'+arg,type=Path,required=True)
    parser.add_argument('--measure-io',action='store_true')
    parser.add_argument('--stream', action='store_true', help='compare direct compressed extraction with the native cache')
    a=parser.parse_args()
    probe=Probe()
    answer=dict(runs=[],t3_sha256=hashlib.sha256(a.t3.read_bytes()).hexdigest())
    with tempfile.TemporaryDirectory(dir=a.output.resolve().parent) as tmp:
        work=Path(tmp)
        repo=work/'fixture'
        prepare(repo,a.fixture.resolve())
        file_count = len(list(repo.rglob('*.ts')))
        assert file_count in (256, 1615)
        answer['typescript_files'] = file_count
        candidate = 'streamed' if a.stream else 'compressed'
        for pair,order in enumerate([('builtin',candidate),(candidate,'builtin')]):
            for arm in order:
                with tempfile.TemporaryDirectory(dir=work) as cell:
                    image=Image(Path(cell))
                    try:
                        image.attach()
                        top=image.mount
                        (top/'.metadata_never_index').touch()
                        trace=dict(checkout_compressed=[])
                        probe.control(top)
                        control=probe.control_data
                        shim = Path(cell)/'shim'
                        shim.mkdir()
                        helper = Path(__file__).with_name('cache_stage.py').resolve()
                        log = Path(cell)/'stage.json'
                        cache = top/'profile/caches/worktree-checkouts'
                        native='/opt/homebrew/bin/git'
                        # The normal T3 binary owns all validation and publication. Only the
                        # private Git materialization call receives the alternate representation.
                        wrapper = ('#!/bin/sh\ncase "${GIT_INDEX_FILE:-}" in '+shlex.quote(str(cache))+
                            '/*/.staging-*/index) exec '+shlex.join([sys.executable,str(helper),str(cache),str(log),arm,native])+
                            ' "$@";;\nesac\nexec '+shlex.quote(native)+' "$@"\n')
                        (shim/'git').write_text(wrapper)
                        (shim/'git').chmod(0o755)
                        def after(i,path):
                            files = list(path.rglob('*.ts'))
                            assert len(files) == file_count
                            count = sum(bool(p.stat().st_flags & 32) for p in files)
                            expected = json.loads(log.read_text())['compressed'] if i else 0
                            assert count == expected and (not i or arm == 'builtin' or count > 0), (i, count, expected)
                            trace['checkout_compressed'].append(count)
                        params=SimpleNamespace(t3=a.t3.resolve(),node='/opt/homebrew/bin/node',path=str(shim)+':/opt/homebrew/bin:/usr/bin:/bin',
                                      fixture_repo=repo,mixed=False,persistent=True,cache_sample_paths=[Path("random.bin")],after_probe=after)
                        if a.measure_io:
                            def sample_phase(position,pid):
                                # ps time includes the T3 process itself; children are excluded.
                                cpu=subprocess.check_output(['/bin/ps','-p',str(pid),'-o','time='],text=True).strip()
                                counts=probe.counters(top)
                                trace.setdefault('snapshots',[]).append(dict(position=position,device=counts,t3_process_cpu=cpu))
                            params.phase_sample=sample_phase
                        r=trial(params,top,'builtin',image.sample)
                        trace["build"]=json.loads(log.read_text())
                        rows=[]
                        for c in r['creates']:
                            rows.append({k:c[k] for k in ('index','ms','first_status_ms','second_status_ms','status','checksum','storage')})
                        answer['runs'].append(dict(pair=pair,arm=arm,trace=trace,records=rows,whole=r['whole_volume'],
                                       readiness_ms=r['after_first_response_to_cache_observed_ms'],counter_control=control))
                        a.output.write_text(json.dumps(answer,indent=2)+'\n')
                        print(pair,arm,r['whole_volume'],trace,flush=True)
                    finally:
                        image.detach()

if __name__=='__main__': main()
