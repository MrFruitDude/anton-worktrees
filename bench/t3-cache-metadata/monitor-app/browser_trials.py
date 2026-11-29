"""Replay the warm thread-open UI check on saved disposable checkout profiles."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from thread_open import port, service, wait
from thread_open_holdout import insert_transcripts
from webdriver import visit

ROOT = Path(sys.argv[1]).resolve()
SERIES = sys.argv[2]
NODE = '/opt/homebrew/bin/node'


def ui(root):
    home, repo, profile = (root / name for name in ('home', 'fixture', 'profile'))
    env = {key: str(root / key.lower()) for key in ('XDG_CACHE_HOME', 'XDG_CONFIG_HOME',
                                                      'XDG_DATA_HOME', 'XDG_STATE_HOME')}
    env.update(HOME=str(home), PATH='/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin',
               LANG='C.UTF-8', T3CODE_HOME=str(profile), DO_NOT_TRACK='1',
               GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               SHELL='/bin/zsh', ZDOTDIR=str(home), T3_BENCH_FSMN='0')
    trees = sorted((profile / 'worktrees' / 'fixture').glob('bench-*'))
    trees = [tree for tree in trees if not tree.name.startswith('bench-miss-')]
    assert len(trees) == 2
    db = profile / 'userdata' / 'statev2.sqlite'
    with sqlite3.connect(db) as conn:
        seeded = conn.execute(
            "select count(*) from orchestration_v2_projection_threads where thread_id like 'fixture-%'"
        ).fetchone()[0]
    if not seeded:
        insert_transcripts(db, trees, 80)
    else:
        assert seeded == 2
    number = port()
    url = f'http://127.0.0.1:{number}'
    entry = ROOT / 'entry.mjs'
    t3 = [NODE, entry, '--host', '127.0.0.1', '--port', str(number), '--base-dir', profile,
          '--no-browser', '--auto-bootstrap-project-from-cwd', '--log-level', 'error']
    with service(t3, root / 'thread-browser-t3.log', repo, env) as t3_process:
        wait(url + '/.well-known/t3/environment', t3_process)
        pairing = subprocess.run([NODE, entry, 'auth', 'pairing', 'create', '--json',
                                  '--base-dir', profile], check=True, capture_output=True,
                                 env=env, timeout=30).stdout
        credential = json.loads(pairing)['credential']
        result = visit(root, ROOT, env, url, credential)
    git = '/opt/homebrew/bin/git'
    for repo_path in [repo, *trees, *(profile / 'worktrees' / 'fixture').glob('bench-miss-*')]:
        subprocess.run([git, '-C', repo_path, 'fsmonitor--daemon', 'stop'], env=env, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        status = subprocess.run([git, '-C', repo_path, 'fsmonitor--daemon', 'status'],
                                env=env, timeout=10, capture_output=True)
        assert status.returncode != 0
    return result


schedule = [('01', 'native'), ('01', 'witness'), ('02', 'witness'), ('02', 'native')]
rows = []
for session, arm in schedule:
    row = {'session': session, 'arm': arm, **ui(ROOT / f'{SERIES}-{session}-{arm}')}
    rows.append(row)
    print(json.dumps(row), flush=True)
    (ROOT / 'ui-results.json').write_text(json.dumps(rows, indent=2) + '\n')
