"""Replace only the collection of regular-file metadata in T3's private restater."""

import argparse
import json
from pathlib import Path
from patch import once


def patch(source, library, check):
    start = source.index('const restate = fn$1("WorktreeCheckoutCache.restate")')
    end = source.index("const directoryTimes", start)
    section = source[start:end]
    old = "const stats = yield* statEntries(input.root, paths);\n\t\t\tconst restated = restatIndex(parsed, stats, { verify: input.verify });"
    section = once(
        section,
        old,
        """let stats = [];
            let nativeRegular = false;
            let restated = null;
            if (paths.length >= 128) {
                restated = yield* promise(async () => {
                    try {
                        if (!bulkFn) {
                            const koffi = requireForFfi("koffi");
                            bulkFn = koffi.load(LIBRARY).func("int anton_restat_regular(const char*, const void*, size_t, const void*, size_t, void*, size_t, uint32_t)");
                        }
                        const names = Buffer.from(paths.join("\\0"),"utf8");
                        const offsets = Buffer.allocUnsafe(4*paths.length);
                        for (let i=0;i<paths.length;i++) offsets.writeUInt32LE(parsed.entries[i].offset,4*i);
                        const bytes = Buffer.from(parsed.bytes);
                        const rc = await new Promise((resolve,reject) => bulkFn.async(
                            input.root,names,names.length,offsets,paths.length,bytes,bytes.length,Number(input.verify),
                            (err,code) => err ? reject(err) : resolve(code)));
                        if (rc !== 0) return null;
                        Crypto.createHash("sha1").update(bytes.subarray(0,-20)).digest().copy(bytes,bytes.length-20);
                        return bytes;
                    } catch { return null; }
                });
                nativeRegular = restated !== null;
            }
            if (!nativeRegular || CHECK) {
                stats = yield* statEntries(input.root, paths);
                const reference = restatIndex(parsed,stats,{verify:input.verify});
                if (nativeRegular) {
                    if (!reference || !Buffer.from(reference).equals(restated))
                        throw new Error("bulk metadata differs from native T3");
                } else { restated=reference; }
            }""".replace("LIBRARY", json.dumps(str(library))).replace(
            "CHECK", "true" if check else "false"
        ),
    )
    section = once(
        section,
        "return {\n\t\t\t\tpaths,",
        "return {\n                nativeRegular,\n\t\t\t\tpaths,",
    )
    s = source[:start] + "let bulkFn;\n        " + section + source[end:]
    return once(
        s,
        "timings.restatEnd = performance.now();",
        "timings.restatEnd = performance.now(); timings.usedBulk = restated?.nativeRegular === true;",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for n in ("source", "output", "library"):
        p.add_argument(n, type=Path)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    a.output.write_text(patch(a.source.read_text(), a.library, a.check))
