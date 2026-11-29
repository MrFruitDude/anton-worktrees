"""Make a measured source variant of the .5413 Node SEA JavaScript asset."""

import argparse
import json
from pathlib import Path


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"expected one match for {old[:90]!r}")
    return source.replace(old, new)


def transform(source, helper, audit):
    # Instrument only this cache constructor. The control receives the identical
    # diagnostic calls for the existing registration/population transaction.
    i = source.index('const create = fn$1("WorktreeCheckoutCache.create")')
    j = source.index("const removeIfAbandoned", i)
    before, code, after = source[:i], source[i:j], source[j:]
    code = once(
        code,
        "const populate = gen$1(function* () {",
        """const timings = { start: performance.now() };
            const populate = gen$1(function* () {
                timings.registered = performance.now();""",
    )
    code = once(
        code,
        'const files = path.join(base.directory, "files");',
        """const files = path.join(base.directory, "files");
                timings.cloneStart = performance.now();""",
    )
    end_copy = "if (!(yield* directoriesUnchanged(base))) return yield* reject(base);\n\t\t\t\tif (yield* fileSystem.exists(target.indexHook))"
    code = once(
        code,
        end_copy,
        "timings.cloneEnd = performance.now();\n                " + end_copy,
    )
    code = once(
        code,
        "if (restated === null) return yield* reject(base);",
        "timings.restatEnd = performance.now();\n                if (restated === null) return yield* reject(base);",
    )
    code = once(
        code,
        "if (target === null) return false;",
        """timings.end = performance.now();
            timings.success = target !== null;
            yield* promise(() => NodeFSP.appendFile(AUDIT, JSON.stringify(timings)+"\\n"));
            if (target === null) return false;""".replace(
            "AUDIT", json.dumps(str(audit))
        ),
    )
    if not helper:
        return before + code + after
    pre = """let staged = null;
            const exact = entries.filter(e => e.tree === requested.tree);
            const attempt = task => tryPromise({try: task, catch: e => new WorktreeCheckoutCacheError({detail: String(e)})});
            const inspectEntry = async entry => {
                const stats = await Promise.all(["files","index","directories"].map(n =>
                    NodeFSP.lstat(path.join(entry.directory,n), {bigint:true})));
                if (!stats[0].isDirectory() || !stats[1].isFile() || !stats[2].isFile()) throw Error("incomplete entry");
                return stats.map(s => [s.dev,s.ino,s.size,s.mtimeNs,s.ctimeNs].join(":")).join("/");
            };
            const runHelper = (op,src,dst) => new Promise((ok,fail) => {
                NodeChildProcess.execFile(HELPER,[op,src,dst],{maxBuffer:65536},(error) => error ? fail(error) : ok());
            });
            const startStage = async entry => {
                const version = await inspectEntry(entry);
                const dir = await NodeFSP.mkdtemp(path.join(requested.bucket,".staging-anton-"));
                const snapshot = path.join(dir,"data");
                timings.stageStart = performance.now();
                // Settle both outcomes even when registration fails before asking for the result.
                const done = runHelper("stage",path.join(entry.directory,"files"),snapshot).then(
                    () => { timings.stageEnd=performance.now(); return true; }, () => false);
                return {dir,snapshot,version,entry,done};
            };
            const finishStage = async () => {
                if (staged) {
                    await staged.done;
                    await NodeFSP.rm(staged.dir,{recursive:true,force:true});
                }
            };
            """
    code = once(
        code,
        "const populate = gen$1",
        pre.replace("HELPER", json.dumps(str(helper))) + "const populate = gen$1",
    )
    old = 'if ((yield* git("register", input.cwd, ['
    code = once(
        code,
        old,
        """if (exact.length === 1 && (yield* directoriesUnchanged(exact[0]))) {
                    staged = yield* attempt(() => startStage(exact[0])).pipe(orElseSucceed(() => null));
                }
                """
        + old,
    )
    # Check the exact entry/config again AFTER registration. A changed prediction
    # takes the complete baseline path; no speculative files enter this worktree.
    old = "if (!(yield* directoriesUnchanged(base))) return yield* reject(base);"
    offset = code.index(old)
    code = (
        code[:offset]
        + """let useStage = false;
                if (staged && staged.entry.directory === base.directory && base.tree === target.tree) {
                    useStage = yield* attempt(async () => await staged.done &&
                        staged.version === await inspectEntry(base)).pipe(orElseSucceed(() => false));
                }
                if (!useStage && !(yield* directoriesUnchanged(base))) return yield* reject(base);"""
        + code[offset + len(old) :]
    )
    old = "yield* forEach$1(yield* fileSystem.readDirectory(files), (name) => clone(path.join(files, name), path.join(worktreePath, name)), { discard: true });"
    code = once(
        code,
        old,
        """if (useStage) {
                    yield* attempt(() => runHelper("publish",staged.snapshot,worktreePath));
                    timings.usedStage = true;
                } else {
                    """
        + old
        + """
                }""",
    )
    code = once(
        code,
        "}));\n\t\t\ttimings.end =",
        """}).pipe(onExit$1(() => attempt(finishStage))));
            timings.end =""",
    )
    return before + code + after


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for n in ("source", "output", "audit"):
        parser.add_argument(n, type=Path)
    parser.add_argument("--helper", type=Path)
    a = parser.parse_args()
    a.output.write_text(transform(a.source.read_text(), a.helper, a.audit))
