"""Export verified TypeScript blobs from the pinned public T3 source manifest."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

def make(repo, manifest, output, all_typescript=False):
    with gzip.open(manifest, 'rt') as f:
        entries = json.load(f)['integrity']['tracked_content_hashes'][0]
    names = sorted(p for p in entries if p.startswith('apps/server/src/') and p.endswith('.ts'))
    sizes = subprocess.check_output(['git','-C',repo,'cat-file','--batch-check=%(objectsize)'],
        input=b''.join(entries[p]['index_oid'].encode()+b'\n' for p in names),
        env={**os.environ,'GIT_NO_LAZY_FETCH':'1','GIT_ALLOW_PROTOCOL':''}).splitlines()
    assert len(names) == len(sizes)
    lengths = dict(zip(names, map(int, sizes)))
    selected = sorted(names, key=lambda p: (-lengths[p], p))
    if not all_typescript:
        selected = selected[:256]
    assert len(selected) == (1615 if all_typescript else 256)
    environment = {**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""}
    with subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], env=environment,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as batch, tarfile.open(output, "w:gz") as archive:
        for name in selected:
            entry = entries[name]
            oid = entry["index_oid"].encode()
            batch.stdin.write(oid + b"\n")
            batch.stdin.flush()
            got, kind, size = batch.stdout.readline().split()
            assert got == oid and kind == b"blob" and int(size) == lengths[name]
            data = batch.stdout.read(int(size))
            assert batch.stdout.read(1) == b"\n" and hashlib.sha256(data).hexdigest() == entry["sha256"]
            meta = tarfile.TarInfo(name)
            meta.size = len(data)
            meta.mode = int(entry["git_mode"], 8) & 0o777
            archive.addfile(meta, io.BytesIO(data))
        batch.stdin.close()
        assert batch.wait() == 0
    print(len(selected), sum(lengths[p] for p in selected))

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('repo','manifest','output'):
        p.add_argument('--'+name,type=Path,required=True)
    p.add_argument("--all-typescript", action="store_true")
    make(**vars(p.parse_args()))
