"""Compare stocked and candidate .5413 on cache hits of the same opt-in fixture."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import time

from thread_open import port, service, wait
from t3_large_linux import PersistentRpc, NODE_RPC
from bootstrap_index import read_v2

NODE = '/opt/homebrew/bin/node'
GIT = '/opt/homebrew/bin/git'
def configure(runtime, fixture, plain):
    global ROOT, FIXTURE, BUNDLE, RPC, PLAIN, SERIES
    ROOT, FIXTURE = runtime.resolve(), fixture.resolve()
    BUNDLE = ROOT / 'entry.mjs'
    RPC = ROOT / 'connection.mjs'
    RPC.write_text(NODE_RPC)
    PLAIN = plain
    SERIES = os.getenv('T3_BENCH_SERIES', 'plain' if PLAIN else 'trace')


PATH = '/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'


def output(*args, env, cwd=None, check=True):
    return subprocess.run(list(map(str, args)), cwd=cwd, env=env, capture_output=True,
                          timeout=35, check=check)


def answer(*args, **kwargs):
    return output(*args, **kwargs).stdout.decode().strip()


def status(path, env, trace, *, oracle=False):
    start = time.perf_counter_ns()
    config = ['-c', 'core.fsmonitor=false'] if oracle else []
    out = output(GIT, '-C', path, *config, 'status', '--porcelain=v1', '-z',
                 '--untracked-files=all', env=env if oracle or PLAIN else {
                    **env, 'GIT_TRACE2_EVENT': str(trace), 'GIT_TRACE_FSMONITOR': str(trace)+'.fsm',
                 }).stdout
    ms = (time.perf_counter_ns() - start) / 1e6
    params = {}
    if not oracle and not PLAIN:
        for line in trace.read_text().splitlines():
            row = json.loads(line)
            if row['event'] == 'data' and row.get('category') == 'fsm_client':
                params[row['key']] = row['value']
    return {'ms': ms, 'lines': sorted(os.fsdecode(s) for s in out.split(b'\0') if s),
            'monitor_trace': params}


def trial(session, arm, *, profile_root=None, retain_witness=False, home_root=None):
    root = profile_root if profile_root is not None else ROOT / f'{SERIES}-{session}-{arm}'
    root.mkdir(parents=True, exist_ok=True)
    repo, profile = root / 'fixture', root / 'profile'
    home_root = root if home_root is None else home_root
    home = home_root / 'home'
    home.mkdir(parents=True)
    env = {k: str(home_root / k.lower()) for k in ('XDG_CACHE_HOME', 'XDG_CONFIG_HOME',
                                                'XDG_DATA_HOME', 'XDG_STATE_HOME')}
    marker = root / 'hit.jsonl'
    env.update(HOME=str(home), PATH=PATH, LANG='C.UTF-8', T3CODE_HOME=str(profile),
               DO_NOT_TRACK='1', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               SHELL='/bin/zsh', ZDOTDIR=str(home), T3_BENCH_FSMN_LOG=str(marker),
               T3_BENCH_FSMN={'candidate': '1', 'witness': 'witness', 'native': '0'}[arm],
               T3_BENCH_WITNESS_ROOT=str(root / 'witnesses'))
    (home / '.zprofile').write_text('export PATH=' + shlex.quote(PATH) + '\n')
    answer(GIT, 'clone', '--quiet', '--no-local', FIXTURE, repo, env=env)
    for key, val in {'core.fsmonitor': 'true', 'index.threads': '1'}.items():
        answer(GIT, '-C', repo, 'config', key, val, env=env)
    head = answer(GIT, '-C', repo, 'rev-parse', 'HEAD', env=env)
    tree = answer(GIT, '-C', repo, 'rev-parse', 'HEAD^{tree}', env=env)
    files = [line.split(b'\t', 1)[1] for line in output(
        GIT, '-C', repo, 'ls-tree', '-r', '-z', 'HEAD', env=env).stdout.split(b'\0')[:-1]]
    assert head == '81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974'
    assert tree == 'b9fd7825cf27b09c946322d8f54d52884813154b'
    assert len(files) == 6001
    targets = [os.fsdecode(p) for p in files if (repo / os.fsdecode(p)).stat().st_size][:2]
    assert len(targets) == 2
    number = port()
    command = [NODE, BUNDLE, '--host', '127.0.0.1', '--port', str(number), '--base-dir', profile,
               '--no-browser', '--auto-bootstrap-project-from-cwd', '--log-level', 'error']
    trees = []
    rows = []
    client = None

    try:
        with service(command, root / 't3.log', repo, env) as process:
            descriptor = wait(f'http://127.0.0.1:{number}/.well-known/t3/environment', process)
            assert descriptor['capabilities']['fastWorktreeCheckout'] is True
            token = answer(NODE, BUNDLE, 'auth', 'session', 'issue',
                           '--scope', 'source-control:write', '--scope', 'filesystem:read',
                           '--scope', 'orchestration:read', '--scope', 'settings:write',
                           '--ttl', '15m', '--token-only', '--base-dir', profile, env=env)
            client = PersistentRpc(Path(NODE), number, token, env, RPC)
            assert client.request('server.getSettings', {})[0]['fastWorktreeCheckout'] is False
            assert client.request('server.updateSettings', {'patch': {'fastWorktreeCheckout': True}})[0]['fastWorktreeCheckout']
            cache = profile / 'caches' / 'worktree-checkouts'
            def published():
                return [p for p in cache.glob('*/*/directories')
                        if len(p.parent.name) == 57 and not p.parent.name.startswith('.')]
            for scenario in ('miss', 'clean', 'edit_and_mode'):
                before = time.perf_counter_ns()
                result, ws_ms, _ = client.request(
                    'vcs.createWorktree', {'cwd': str(repo), 'refName': 'main',
                                           'newRefName': f'bench-{scenario}', 'path': None})
                checkout = (time.perf_counter_ns() - before) / 1e6
                path = Path(result['worktree']['path']).resolve(strict=True)
                trees.append(path)
                record = {'scenario': scenario, 'checkout_ms': checkout, 'ws_ms': ws_ms}
                rows.append(record)
                if scenario == 'miss':
                    deadline = time.monotonic() + 30
                    while not published() and time.monotonic() < deadline:
                        time.sleep(.02)
                    assert not marker.exists()
                    assert len(published()) == 1, 'cache did not publish under core.fsmonitor=true'
                    record['cache_ready_from_miss_ms'] = (time.perf_counter_ns() - before) / 1e6
                    record['cache_wait_after_miss_ms'] = record['cache_ready_from_miss_ms'] - checkout
                    if arm == 'witness':
                        prep = json.loads(marker.with_name(marker.name + '.warm').read_text().splitlines()[0])
                        assert prep['prepared'], prep
                        record['witness_setup'] = prep
                    continue
                hit = json.loads(marker.read_text().splitlines()[-1])
                assert hit['worktree'] == str(path), 'expected a confirmed restore hit'
                record['handoff'] = hit
                if arm != 'native' and not hit['installed']:
                    raise RuntimeError(f'native fallback used: {hit}')
                if arm == 'witness':
                    assert hit.get('witness'), hit
                pointer = (path / '.git').read_text().strip().removeprefix('gitdir: ')
                index = (path / pointer / 'index').resolve(strict=True)
                if hit['installed']:
                    stamp = index.stat().st_mtime_ns
                    parsed, exts = read_v2(index.read_bytes())
                    fsm = exts[b'FSMN']
                    token, bitmap = fsm[12:].split(b'\0', 1)
                    assert hashlib.sha256(token).hexdigest() == hit['token_sha256']
                    assert bitmap == bytes.fromhex('000000140000000000000001000000000000000000000000')
                    assert stamp == 1_000_000_000 and len(parsed) == len(files)
                    record['handoff_index'] = {'mtime_ns': stamp, 'valid_entries': len(parsed),
                                               'token_verified': True}
                if scenario == 'edit_and_mode':
                    edit, mode = (path / p for p in targets)
                    before = edit.stat()
                    with edit.open('r+b') as f:
                        byte = f.read(1)
                        f.seek(0)
                        f.write(bytes([byte[0] ^ 1]))
                    os.utime(edit, ns=(before.st_atime_ns, before.st_mtime_ns))
                    assert (edit.stat().st_size, edit.stat().st_mtime_ns) == (before.st_size, before.st_mtime_ns)
                    mode_before = stat.S_IMODE(mode.stat().st_mode)
                    mode.chmod(mode_before ^ stat.S_IXUSR)
                    assert stat.S_IMODE(mode.stat().st_mode) == (mode_before ^ stat.S_IXUSR)
                expected = sorted(' M '+p for p in targets) if scenario == 'edit_and_mode' else []
                record['first_status'] = status(path, env, root / f'{scenario}.trace')
                record['combined_ms'] = checkout + record['first_status']['ms']
                # Independent status with a new zero-stat index. Never let it modify the native index.
                oracle = root / 'oracle-index'
                oracle_env = {**env, 'GIT_INDEX_FILE': str(oracle)}
                answer(GIT, '-C', path, '-c', 'core.fsmonitor=false', 'read-tree', 'HEAD', env=oracle_env)
                oracle_result = status(path, oracle_env, None, oracle=True)['lines']
                oracle.unlink()
                record['oracle'] = oracle_result
                record['status_matches_oracle'] = record['first_status']['lines'] == oracle_result
                assert oracle_result == expected
                if arm != 'native':
                    assert record['status_matches_oracle'], record
                assert answer(GIT, '-C', path, 'rev-parse', 'HEAD', env=env) == head
                print(json.dumps({'arm': arm, 'session': session, **record}), flush=True)
    finally:
        if client is not None:
            client.close()
        for path in trees + [repo]:
            output(GIT, '-C', path, 'fsmonitor--daemon', 'stop', env=env, check=False)
            result = output(GIT, '-C', path, 'fsmonitor--daemon', 'status', env=env, check=False)
            assert result.returncode != 0, f'daemon still running: {path}'
        if arm == 'witness' and not retain_witness:
            import shutil
            location = root / 'witnesses'
            if location.exists():
                for sealed in location.glob('*/files'):
                    output('/usr/bin/chflags', '-R', 'nouchg', sealed, env=env)
                shutil.rmtree(location)
    return {'arm': arm, 'head': head, 'tree': tree, 'tracked': len(files), 'rows': rows,
            'cleanup_daemons_stopped': True}


if __name__ == '__main__':
    configure(Path(sys.argv[1]), Path(sys.argv[2]), '--plain' in sys.argv[3:])
    result = {'git': subprocess.check_output([GIT, '--version'], text=True).strip(),
              'macos': subprocess.check_output(['sw_vers', '-productVersion'], text=True).strip(),
              'status_traced': not PLAIN, 'sessions': []}
    candidate = 'witness' if '--witness' in sys.argv[3:] else 'candidate'
    schedule = [('01', 'native'), ('01', candidate), ('02', candidate), ('02', 'native')]
    for session, arm in schedule:
        result['sessions'].append(trial(session, arm))
        (ROOT / f'results-{SERIES}.json').write_text(json.dumps(result, indent=2) + '\n')
