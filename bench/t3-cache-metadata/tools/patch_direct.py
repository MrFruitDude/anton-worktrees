"""Write compressed bytes at the two private T3 cache creation sites."""

import argparse, json
from pathlib import Path
from patch import once


def transform(s, library):
    mark = 'const restate = fn$1("WorktreeCheckoutCache.restate")'
    writer = """
        let directMeta;
        const writePrivateMetadata = (target, data) => {
            if (data.length < 16384 || data.length > 1048576) return fileSystem.writeFile(target,data);
            return tryPromise({
                try: async () => {
                    let folder;
                    try {
                        if (!directMeta) directMeta = requireForFfi("koffi").load(LIBRARY)
                            .func("int anton_write_meta(const char*, const void*, size_t, uint32_t)");
                        folder = await NodeFSP.mkdtemp(target + ".direct-");
                        const staged = path.join(folder,"file");
                        const result = await new Promise((resolve,reject) => directMeta.async(
                            staged,data,data.length,0o666,(err,rc) => err ? reject(err) : resolve(rc)));
                        if (result !== 0) return false;
                        await NodeFSP.rename(staged,target);
                        return true;
                    } catch { return false; }
                    finally {
                        // The file has already moved on success. Cache pruning also
                        // removes abandoned private folders after interrupted writes.
                        if (folder) await NodeFSP.rm(folder,{recursive:true,force:true}).catch(() => {});
                    }
                },
                catch: cause => new WorktreeCheckoutCacheError({detail:String(cause)})
            }).pipe(flatMap$3(installed => installed ? void_$2 : fileSystem.writeFile(target,data)));
        };
        """.replace("LIBRARY", json.dumps(str(library)))
    s = once(s, mark, writer + mark)
    begin = s.index(mark)
    end = s.index("const directoryTimes", begin)
    body = once(
        s[begin:end],
        "fileSystem.writeFile(temporary, restated)",
        "(input.verify ? fileSystem.writeFile(temporary, restated) : writePrivateMetadata(temporary, restated))",
    )
    s = s[:begin] + body + s[end:]
    return once(
        s,
        'fileSystem.writeFileString(path.join(entryDirectory, "directories"), list.map((directory, index) => `${times[index]}\\0${directory}\\0`).join(""))',
        'writePrivateMetadata(path.join(entryDirectory, "directories"), Buffer.from(list.map((directory,index) => `${times[index]}\\0${directory}\\0`).join(""),"utf8"))',
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "output", "library"):
        p.add_argument(key, type=Path)
    a = p.parse_args()
    a.output.write_text(transform(a.source.read_text(), a.library))
