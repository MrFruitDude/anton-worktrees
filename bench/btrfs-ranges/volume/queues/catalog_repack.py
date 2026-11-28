"""Repack a disposable copy of the public promisor catalog, preserving every local object."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import tempfile
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--catalog", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
args = parser.parse_args()
src = args.catalog
out = args.output
env=dict(PATH='/usr/bin:/bin',HOME='/nonexistent',LC_ALL='C',GIT_CONFIG_NOSYSTEM='1',
         GIT_CONFIG_GLOBAL='/dev/null',GIT_NO_LAZY_FETCH='1',GIT_ALLOW_PROTOCOL='')
def call(repo,*args):
    return subprocess.run(['git','-C',repo,*args],env=env,capture_output=True,check=True,timeout=450).stdout
def shape(repo):
    h=hashlib.sha256()
    raw=call(repo,'cat-file','--batch-all-objects','--batch-check=%(objectname) %(objecttype) %(objectsize)')
    rows=raw.splitlines(); assert rows==sorted(rows)
    h.update(raw)
    packs=repo/'objects/pack'
    return dict(objects=len(rows),object_manifest_sha256=h.hexdigest(),
         catalog_file_bytes=sum(x.stat().st_size for x in repo.rglob('*') if x.is_file() and not x.is_symlink()),
         pack_bytes=sum(x.stat().st_size for x in packs.glob('*.pack')),
         packs=len(list(packs.glob('*.pack'))), refs_sha256=hashlib.sha256(call(repo,'show-ref')).hexdigest())
def measure(fn):
    cpu=resource.getrusage(resource.RUSAGE_CHILDREN);now=time.monotonic()
    result=fn();end=resource.getrusage(resource.RUSAGE_CHILDREN)
    return result,dict(wall=time.monotonic()-now,cpu=end.ru_utime+end.ru_stime-cpu.ru_utime-cpu.ru_stime)
with tempfile.TemporaryDirectory(prefix='anton-public-repack-') as tmp:
    repo=Path(tmp)/'catalog';shutil.copytree(src,repo,symlinks=True)
    before=shape(repo)
    result=dict(before=before)
    try:
        _,result['repack']=measure(lambda:call(repo,'-c','pack.threads=1','-c','pack.windowMemory=32m','repack','-ad','--keep-unreachable'))
        result['after']=shape(repo)
        for field in ('objects','object_manifest_sha256','refs_sha256'):
            assert before[field]==result['after'][field]
        call(repo,'fsck','--connectivity-only','--no-dangling')
        result['verified']=True
    finally:
        out.write_text(json.dumps(result,indent=2)+'\n')
