"""Install a Git-issued FSMN token on a verified SHA-1 v2 checkout index."""
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import time

import witness


def ms(start):
    return round((time.perf_counter_ns() - start) / 1e6, 3)


def git(repo, *args, alt=None):
    clean = {key: val for key, val in os.environ.items() if not key.startswith('GIT_')}
    clean.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
    if alt is not None:
        clean['GIT_INDEX_FILE'] = str(alt)
    return subprocess.run(
        ['/opt/homebrew/bin/git', *args], cwd=repo, env=clean, check=True,
        capture_output=True, timeout=20,
    ).stdout


def read_v2(data):
    if len(data) < 32 or data[:8] != b'DIRC\0\0\0\x02':
        raise ValueError('expected SHA-1 v2 index')
    if hashlib.sha1(data[:-20]).digest() != data[-20:]:
        raise ValueError('bad SHA-1 index checksum')
    count = struct.unpack_from('>I', data, 8)[0]
    rows = []
    offset = 12
    for _ in range(count):
        flags, = struct.unpack_from('>H', data, offset + 60)
        if flags & 0xf000:
            raise ValueError('unsupported entry flags')
        begin = offset + 62
        end = data.index(b'\0', begin, len(data) - 20)
        name = os.fsdecode(data[begin:end])
        if min(end - begin, 4095) != flags or any(
            part in ('', '.', '..', '.git') for part in name.split('/')
        ):
            raise ValueError('unsupported entry path')
        mode, = struct.unpack_from('>I', data, offset + 24)
        rows.append((name, mode, data[offset + 40:offset + 60]))
        offset += (end + 8 - offset) & ~7
    exts = {}
    while offset < len(data) - 20:
        tag, size = struct.unpack_from('>4sI', data, offset)
        end = offset + 8 + size
        if tag in exts or end > len(data) - 20:
            raise ValueError('invalid extension')
        exts[tag] = data[offset:end]
        offset = end
    if offset != len(data) - 20:
        raise ValueError('invalid index')
    return rows, exts


def native_token(repo, admin):
    start = time.perf_counter_ns()
    try:
        git(repo, 'fsmonitor--daemon', 'status')
    except subprocess.CalledProcessError:
        try:
            git(repo, 'fsmonitor--daemon', 'start')
        except subprocess.CalledProcessError:
            git(repo, 'fsmonitor--daemon', 'status')
    daemon_ms = ms(start)
    start = time.perf_counter_ns()
    with tempfile.TemporaryDirectory(prefix='t3-token-', dir=admin) as private:
        alt = Path(private) / 'index'
        config = ('-c', 'index.version=2', '-c', 'index.skipHash=false',
                  '-c', 'index.threads=1', '-c', 'core.splitIndex=false',
                  '-c', 'core.hooksPath=/dev/null', '-c', 'core.untrackedCache=false')
        git(repo, *config, 'read-tree', '--empty', alt=alt)
        rows, exts = read_v2(alt.read_bytes())
        if rows or b'FSMN' in exts:
            raise ValueError('alternate index must start empty')
        git(repo, *config, 'status', '--porcelain=v1', '--untracked-files=no', alt=alt)
        rows, exts = read_v2(alt.read_bytes())
    extension = exts[b'FSMN']
    version, = struct.unpack_from('>I', extension, 8)
    end = extension.index(b'\0', 12)
    token = extension[12:end]
    bitmap_size, bit_count, word_count = struct.unpack_from('>III', extension, end + 1)
    if (rows or version != 2 or not token.startswith(b'builtin:')
            or bit_count != 0 or word_count != 1 or bitmap_size != 20
            or extension[end + 13:] != b'\0' * 12):
        raise ValueError('expected a builtin v2 FSMN token with empty bitmap')
    return extension, {'daemon_ms': daemon_ms, 'token_ms': ms(start),
                       'token_sha256': hashlib.sha256(token).hexdigest()}


def identity(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def prove(repo, rows):
    """Independent proof of regular content and executable bits from actual index rows."""
    start = time.perf_counter_ns()
    byte_count = 0
    dirs = {}
    rootfd = os.open(repo, os.O_DIRECTORY | os.O_NOFOLLOW)
    dirs[''] = rootfd

    def directory(path):
        if path not in dirs:
            parent, _, name = path.rpartition('/')
            dirs[path] = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW,
                                 dir_fd=directory(parent))
        return dirs[path]

    try:
        for path, mode, oid in rows:
            parent, _, leaf = path.rpartition('/')
            parentfd = directory(parent)
            fd = os.open(leaf, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parentfd)
            with os.fdopen(fd, 'rb') as file:
                before = os.fstat(fd)
                if (mode not in (0o100644, 0o100755) or not stat.S_ISREG(before.st_mode)
                        or bool(before.st_mode & stat.S_IXUSR) != (mode == 0o100755)):
                    raise ValueError(f'mode mismatch: {path}')
                digest = hashlib.sha1(f'blob {before.st_size}\0'.encode())
                while chunk := file.read(256 * 1024):
                    digest.update(chunk)
                after = os.stat(leaf, dir_fd=parentfd, follow_symlinks=False)
                if identity(before) != identity(after) or digest.digest() != oid:
                    raise ValueError(f'checkout mismatch: {path}')
                byte_count += before.st_size
    finally:
        for fd in dirs.values():
            os.close(fd)
    return {'files': len(rows), 'bytes': byte_count, 'proof_ms': ms(start)}


def bootstrap(repo, index, cache_entry=None):
    start = time.perf_counter_ns()
    result = {}
    if git(repo, 'config', '--type=bool', '--get', 'core.fsmonitor').strip() != b'true':
        raise ValueError('built-in fsmonitor is opt-in')
    # Keep the conventional Git writer lock across token, proof, and replacement.
    lock = index.with_name('index.lock')
    fd = os.open(lock, os.O_EXCL | os.O_CREAT | os.O_WRONLY, index.stat().st_mode & 0o777)
    committed = False
    try:
        with os.fdopen(fd, 'wb') as stream:
            original = index.read_bytes()
            rows, extensions = read_v2(original)
            # The stock cached index is conservative only if its entry mtimes
            # are at least the timestamp we will apply to the new index.
            offset = 12
            for path, _, _ in rows:
                if struct.unpack_from('>I', original, offset + 8)[0] < 1:
                    raise ValueError(f'index entry mtime predates fallback stamp: {path}')
                offset += (62 + len(os.fsencode(path)) + 8) & ~7
            if not rows or extensions.keys() - {b'TREE'}:
                raise ValueError('unsupported populated index extensions')
            extension, timings = native_token(repo, index.parent)
            result.update(timings)
            if cache_entry is not None and os.getenv('T3_BENCH_WITNESS_ROOT'):
                try:
                    result.update(witness.consume(Path(os.environ['T3_BENCH_WITNESS_ROOT']),
                                                  cache_entry, repo, index.parent, rows))
                except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
                    result['witness'] = False
                    result['witness_fallback'] = str(error)
            if not result.get('witness'):
                result.update(prove(repo, rows))
            admin_start = time.perf_counter_ns()
            if index.read_bytes() != original:
                raise ValueError('index changed during checkout proof')
            payload = original[:-20] + extension
            stream.write(payload + hashlib.sha1(payload).digest())
            stream.flush()
            # Preserve the racy-Git fallback if the daemon is lost or invalidates.
            os.fchmod(stream.fileno(), index.stat().st_mode & 0o777)
            os.utime(stream.fileno(), ns=(1_000_000_000, 1_000_000_000))
            os.fsync(stream.fileno())
        os.replace(lock, index)
        committed = True
        result.update(installed=True, install_ms=ms(admin_start), total_ms=ms(start))
    finally:
        if not committed:
            lock.unlink()
    return result


if __name__ == '__main__':
    start = time.perf_counter_ns()
    try:
        if sys.argv[1] == '--prepare':
            result = witness.prepare(read_v2, prove, *(Path(val) for val in sys.argv[2:]))
        else:
            result = bootstrap(*(Path(val) for val in sys.argv[1:]))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, struct.error) as error:
        result = {'installed': False, 'reason': str(error), 'total_ms': ms(start)}
    print(json.dumps(result))
