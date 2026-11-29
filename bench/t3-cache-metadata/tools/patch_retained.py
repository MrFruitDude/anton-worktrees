"""Keep the compressed, conservative index at handoff on a successful T3 cache hit."""

import argparse
from pathlib import Path
from patch import once


def transform(source):
    s = once(
        source,
        "(input.verify ? fileSystem.writeFile(temporary, restated) : writePrivateMetadata(temporary, restated))",
        "writePrivateMetadata(temporary, restated)",
    )
    s = once(
        s,
        'const refreshNewWorktreeIndex = fn$1("refreshNewWorktreeIndex")(function* (worktreePath) {',
        'const refreshNewWorktreeIndex = fn$1("refreshNewWorktreeIndex")(function* (worktreePath, restoredFromCache) {',
    )
    s = once(
        s,
        "const checkoutSecond = yield* indexSecond;\n\t\t\tyield* refresh();",
        """const checkoutSecond = yield* indexSecond;
            if (restoredFromCache && isSome(checkoutSecond) && checkoutSecond.value === 1) return;
            yield* refresh();""",
    )
    s = once(
        s,
        "const fastCheckout = checkoutCache !== void 0 && options?.fastCheckout === true",
        "let restoredFromCache = false;\n            const fastCheckout = checkoutCache !== void 0 && options?.fastCheckout === true",
    )
    s = once(
        s,
        "flatMap$3((cloned) => cloned ? void_$2 : stockCheckout)",
        "flatMap$3((cloned) => {restoredFromCache = cloned; return cloned ? void_$2 : stockCheckout;})",
    )
    return once(
        s,
        "yield* refreshNewWorktreeIndex(worktreePath).pipe(",
        "yield* refreshNewWorktreeIndex(worktreePath, restoredFromCache).pipe(",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("output", type=Path)
    a = p.parse_args()
    a.output.write_text(transform(a.source.read_text()))
