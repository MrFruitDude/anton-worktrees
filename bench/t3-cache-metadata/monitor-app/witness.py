"""Provision and consume a private, sealed copy of a stock T3 cache entry."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

NATIVE = Path(__file__).with_name('witness_proof')


def key(cache_entry):
    return hashlib.sha256(os.fsencode(cache_entry)).hexdigest()


def identity_from_index(rows):
    stamp = hashlib.sha256()
    for path, mode, oid in rows:
        stamp.update(os.fsencode(path) + b'\0' + mode.to_bytes(4, 'big') + oid)
    return stamp.hexdigest()


def prepare(read_v2, prove, stage, cache_entry, root):
    start = time.perf_counter_ns()
    name = key(cache_entry)
    root.mkdir(mode=0o700, exist_ok=True)
    receipt = root / name
    if receipt.exists():
        raise ValueError('witness already exists')
    slot = Path(tempfile.mkdtemp(prefix='.building-', dir=root))
    seed = slot / 'files'
    staged = (stage / 'index').read_bytes()
    rows, extensions = read_v2(staged)
    if not rows or extensions.keys() - {b'TREE'}:
        raise ValueError('unsupported cache index')
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        if libc.clonefile(os.fsencode(stage / 'files'), os.fsencode(seed), 0):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        clone_ms = (time.perf_counter_ns() - start) / 1e6
        seal_start = time.perf_counter_ns()
        subprocess.run(['/usr/bin/chflags', '-R', 'uchg', seed], check=True, timeout=25)
        seal_ms = (time.perf_counter_ns() - seal_start) / 1e6
        data = prove(seed, rows)
        seedstat = seed.stat()
        (slot / 'receipt.json').write_text(json.dumps({
            'cache_entry': str(cache_entry), 'index_rows': identity_from_index(rows),
            'witness_device': seedstat.st_dev, 'witness_inode': seedstat.st_ino,
            **data,
        }))
        slot.rename(receipt)
    finally:
        if slot.exists():
            if seed.exists():
                subprocess.run(['/usr/bin/chflags', '-R', 'nouchg', seed], check=True, timeout=25)
            shutil.rmtree(slot)
    return {'prepared': True, 'cache_entry': str(cache_entry), **data,
            'clone_ms': clone_ms, 'seal_ms': seal_ms,
            'total_ms': (time.perf_counter_ns() - start) / 1e6}


def consume(root, cache_entry, repo, admin, rows):
    start = time.perf_counter_ns()
    slot = root / key(cache_entry)
    seed = slot / 'files'
    receipt = json.loads((slot / 'receipt.json').read_text())
    info = seed.lstat()
    if (receipt['cache_entry'] != str(cache_entry)
            or receipt['index_rows'] != identity_from_index(rows)
            or (receipt['witness_device'], receipt['witness_inode']) != (info.st_dev, info.st_ino)):
        raise ValueError('witness certificate does not match the active index or receipt')
    with tempfile.NamedTemporaryFile(dir=admin) as paths:
        paths.write(b''.join(os.fsencode(name) + b'\0' for name, _, _ in rows))
        paths.flush()
        result = subprocess.run(
            [NATIVE, seed, repo, paths.name], check=True, capture_output=True,
            text=True, timeout=15,
        ).stdout
    if seed.lstat().st_ino != info.st_ino:
        raise ValueError('witness identity changed')
    summary = result.splitlines()[0]
    if not summary.startswith(f'eligible={len(rows)} fallback=0 '):
        raise ValueError(f'unexpected witness summary: {summary}')
    return {'witness': True, 'files': len(rows), 'bytes': receipt['bytes'],
            'witness_scan': summary, 'proof_ms': (time.perf_counter_ns() - start) / 1e6}
