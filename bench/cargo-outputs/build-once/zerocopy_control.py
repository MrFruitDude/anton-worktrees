"""Compare whole builds with a local sccache hit and an isolated dependency clone."""
import argparse
import importlib.util
import json
import tempfile
import tomllib
from pathlib import Path
from zerocopy_trial import trial

def main():
    p=argparse.ArgumentParser()
    for name in ('cargo','registry-home','lock','parent','output','sccache'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args()
    base=Path(__file__).resolve().parent
    spec=importlib.util.spec_from_file_location('control',base/'sccache/run.py')
    control=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(control)
    cargo=a.cargo.resolve(strict=True)
    lock=tomllib.loads(a.lock.read_text())
    sccache=a.sccache.resolve(strict=True)
    assert control.trial.digest(sccache)==json.loads((base/'sccache/results.json').read_bytes())['binary_sha256']
    out=dict(cargo=control.subprocess.check_output([cargo,'-V'],text=True).strip(),
             compiler_wrapper_sha256=control.trial.digest(sccache),profile='release',runs=[])
    for policy in ('stock','sccache','seed','seed','sccache','stock'):
        with tempfile.TemporaryDirectory(dir=a.parent.resolve()) as folder:
            root=Path(folder)
            if policy=='sccache':
                with tempfile.TemporaryDirectory(dir='/tmp') as socket_tmp, control.private_server(root,sccache,socket_tmp) as (daemon_env,cli,pid,_):
                    wrapper={k:daemon_env[k] for k in ('SCCACHE_DIR','SCCACHE_SERVER_UDS')}
                    wrapper['RUSTC_WRAPPER']=str(sccache)
                    row=trial(root,cargo,a.registry_home,lock,'release',False,wrapper)
                    stats=json.loads(cli('--show-stats','--stats-format','json'))['stats']
                    row['cache_hits']=stats['cache_hits']
                    row['cache_misses']=stats['cache_misses']
            else:
                row=trial(root,cargo,a.registry_home,lock,'release',policy=='seed')
            row['policy']=policy
            out['runs'].append(row)
            a.output.write_text(json.dumps(out,indent=2)+'\n')
            print(policy,row['initial'][1]['wall_ms'],row.get('cache_hits'),flush=True)
if __name__=='__main__': main()
