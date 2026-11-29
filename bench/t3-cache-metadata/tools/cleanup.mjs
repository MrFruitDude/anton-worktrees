// Run the exact emitted writer with controllable I/O completions.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
const bundle = readFileSync(process.argv[2], 'utf8');
const from = bundle.indexOf('let directMeta;');
const to = bundle.indexOf('const restate = fn$1("WorktreeCheckoutCache.restate")', from);
assert(from >= 0 && to > from);
const definition = bundle.slice(from, to);
const make = new Function('path','requireForFfi','NodeFSP','fileSystem','tryPromise',
    'flatMap$3','void_$2','WorktreeCheckoutCacheError', definition+'; return writePrivateMetadata;');
const results=[];
for (const nativeSuccess of [true,false]) {
    for (const cleanupFails of [true,false]) {
        const calls=[];
        const fs = {
            async mkdtemp(){calls.push('create');return 'private';},
            async rename(){calls.push('publish');},
            async rm(){calls.push('cleanup'); if(cleanupFails)throw Error('cleanup');}
        };
        const ffi=()=>({load:()=>({func:()=>({async(...args){args.at(-1)(null,nativeSuccess?0:1);}})})});
        const original = {writeFile(){calls.push('raw');return 'raw result';}};
        const attempt = spec=>({pipe:run=>spec.try().catch(e=>{throw spec.catch(e);}).then(run)});
        const write=make(path,ffi,fs,original,attempt,f=>f,'native result',Error);
        const result=await write('target',Buffer.alloc(16384));
        assert.deepEqual(calls,nativeSuccess?['create','publish','cleanup']:['create','cleanup','raw']);
        assert.equal(result,nativeSuccess?'native result':'raw result');
        results.push({nativeSuccess,cleanupFails,result});
    }
}
console.log(JSON.stringify(results,null,2));
