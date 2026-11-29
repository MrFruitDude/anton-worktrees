"""Compress only the new private index and directory list before T3 publishes a cache entry."""

import argparse
from pathlib import Path
from patch import once

NEEDLE = "yield* recordDirectories(staging, recorded);"
REPLACEMENT = (
    NEEDLE
    + """
                yield* promise(async () => {
                    await Promise.all(["index", "directories"].map(async name => {
                        const original = path.join(staging, name);
                        const replacement = original + ".compress-" + Crypto.randomUUID();
                        try {
                            const info = await NodeFSP.lstat(original);
                            if (!info.isFile() || info.size < 16384 || info.size > 1048576) return;
                            await new Promise((resolve,reject) => NodeChildProcess.execFile("/usr/bin/ditto",
                                ["--noclone","--hfsCompression",original,replacement],
                                error => error ? reject(error) : resolve()));
                            const copy = await NodeFSP.lstat(replacement);
                            if (!copy.isFile() || copy.size !== info.size || copy.mode !== info.mode ||
                                copy.uid !== info.uid || copy.gid !== info.gid) return;
                            const [a,b] = await Promise.all([NodeFSP.readFile(original), NodeFSP.readFile(replacement)]);
                            if (a.equals(b)) await NodeFSP.rename(replacement,original);
                        } catch {
                            // Failure leaves the valid original available in private staging.
                        } finally {
                            await NodeFSP.rm(replacement, {force:true});
                        }
                    }));
                });"""
)

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    a.output.write_text(once(a.source.read_text(), NEEDLE, REPLACEMENT))
