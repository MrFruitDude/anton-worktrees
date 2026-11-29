"""Extract .5413 and instrument its cache-hit handoff in an isolated copy."""
import hashlib
from pathlib import Path
import struct
import sys

package, output = (Path(x).resolve() for x in sys.argv[1:])
bundle = (package / 't3').read_bytes()
assert hashlib.sha256(bundle).hexdigest() == 'd87544dd9f34ec6337c74e01a684a2dd97de10f75b37e9d8f8d4d7aca5c2a1fe'
key = b'binMain.mjs'
offset = -1
while True:
    offset = bundle.index(key, offset + 1)
    begin = offset + len(key) + 8
    if bundle[begin:begin + 19] == b'#!/usr/bin/env node':
        break
length, = struct.unpack_from('<Q', bundle, begin - 8)
asset = bundle[begin:begin + length]
assert hashlib.sha256(asset).hexdigest() == '25d5ca4cd3dd4c88e9c0c2e5f067b1307d77c52af6a97eee7d7526d949f9e1b5'
source = asset.decode()


def replace(before, after):
    global source
    assert source.count(before) == 1, before
    source = source.replace(before, after)


replace('const fastCheckout = checkoutCache', 'let restoredFromCache = false, benchWitness;\nconst fastCheckout = checkoutCache')
replace('flatMap$3((cloned) => cloned ? void_$2 : stockCheckout)',
        'flatMap$3((cloned) => { restoredFromCache = cloned; return cloned ? void_$2 : stockCheckout; })')
replace('refreshNewWorktreeIndex(worktreePath).pipe(', 'refreshNewWorktreeIndex(worktreePath, restoredFromCache, benchWitness).pipe(')
replace('fn$1("refreshNewWorktreeIndex")(function* (worktreePath) {',
        'fn$1("refreshNewWorktreeIndex")(function* (worktreePath, restoredFromCache, benchWitness) {')
replace('const checkoutSecond = yield* indexSecond;',
        '''if (restoredFromCache && (yield* tryPromise({
            try: () => appMonitorHandoff(worktreePath, indexPath, benchWitness),
            catch: (error) => error,
        }).pipe(orElseSucceed(() => false)))) return;
        const checkoutSecond = yield* indexSecond;''')
replace('worktreePath,\n\t\t\t\trefName: checkoutRef,', """worktreePath,
        captureWitness: (entry) => { benchWitness = entry; },
        refName: checkoutRef,""")
replace('if (base.tree === target.tree || changes === null) return target;', """if (base.tree === target.tree || changes === null) {
        if (base.tree === target.tree) input.captureWitness?.(base.directory);
        return target;
    }""")
replace('yield* recordDirectories(staging, recorded);', """yield* recordDirectories(staging, recorded);
    if (process.env.T3_BENCH_FSMN === "witness") yield* tryPromise({
        try: () => appMonitorPrepare(staging, path.join(target.bucket, entryName)),
        catch: (error) => error,
    }).pipe(orElseSucceed(() => undefined));""")
source = source.replace('\n', '\nimport {appMonitorHandoff, appMonitorPrepare} from "./hook_witness.mjs";\n', 1)
(output / 'binMain.mjs').write_text(source)
(output / 'entry.mjs').write_text('import {runCliCommand} from "./binMain.mjs"; await runCliCommand();\n')
for name in ('node_modules', 'client', 'resource-monitor'):
    link = output / name
    if link.exists():
        assert link.is_symlink() and link.resolve() == (package / name).resolve()
    else:
        link.symlink_to(package / name, target_is_directory=True)
