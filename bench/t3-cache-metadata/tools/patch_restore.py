"""Evaluate a bounded parse cache and Git's native racy-index check on APFS."""

import argparse
from pathlib import Path

from patch import once


def transform(source, guard=False, memo=False):
    begin = source.index('const restate = fn$1("WorktreeCheckoutCache.restate")')
    end = source.index("const directoryTimes", begin)
    before, restate, after = source[:begin], source[begin:end], source[end:]
    if memo:
        old = """const parsed = parseIndex(yield* fileSystem.readFile(input.source));
			if (parsed === null) return null;
			const paths = parsed.entries.map((entry) => entry.path);"""
        new = """const inputBytes = Buffer.from(yield* fileSystem.readFile(input.source));
            let cached = lastParsed;
            if (!cached || input.source !== cached.source || !inputBytes.equals(cached.parsed.bytes)) {
                const parsed = parseIndex(inputBytes);
                if (parsed === null) return null;
                const paths = parsed.entries.map(entry => entry.path);
                const names = Buffer.from(paths.join("\\0"), "utf8");
                const offsets = Buffer.allocUnsafe(4 * paths.length);
                for (let i=0; i<paths.length; i++) offsets.writeUInt32LE(parsed.entries[i].offset,4*i);
                cached = {source:input.source, parsed, paths, names, offsets};
                // Limit retained names, offsets, parsed objects and source bytes.
                if (input.verify && inputBytes.length <= 1024 * 1024 && paths.length <= 8192) lastParsed = cached;
            }
            const {parsed, paths} = cached;"""
        restate = once(restate, old, new)
        at = restate.index(
            "const names = Buffer.from(paths.join", restate.index("if (!bulkFn)")
        )
        stop = restate.index("const bytes = Buffer.from(parsed.bytes);", at)
        restate = (
            restate[:at]
            + "const {names, offsets} = cached;\n                        "
            + restate[stop:]
        )
        before += "let lastParsed;\n        "
    if guard:
        # Preserve incumbent validation before changing only the new worktree
        # index timestamp. Keep the private cache's immutable index untouched.
        old = "fileSystem.writeFile(temporary, restated).pipe(andThen(fileSystem.rename(temporary, input.target)))"
        new = """fileSystem.writeFile(temporary, restated).pipe(
                andThen(input.verify ? tryPromise({
                    try: () => NodeFSP.utimes(temporary, 1, 1),
                    catch: cause => new WorktreeCheckoutCacheError({detail: String(cause)})
                }) : void_$2),
                andThen(fileSystem.rename(temporary, input.target)),
                onError(() => fileSystem.remove(temporary).pipe(ignore$2))
            )"""
        restate = once(restate, old, new)
    return before + restate + after


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--guard", action="store_true")
    p.add_argument("--memo", action="store_true")
    a = p.parse_args()
    a.output.write_text(transform(a.source.read_text(), a.guard, a.memo))
