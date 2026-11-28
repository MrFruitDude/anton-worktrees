# Cross-revision sharing on the public T3 source tree

Two fresh Btrfs trials exercised the Rust maintenance command on 13 checkouts at pinned commits. Each contained a sparse selection of public T3 source. Both trials checked 78,259 materialized files and verified independent edits. The initial worker is available on the [experimental branch](https://github.com/MrFruitDude/anton-worktrees/tree/2fbcb998a52fcfe2df34a89e78064d8d6439ddfb).

| Unique allocated file data | Stock Git | Installed worker | After extra standalone scan |
| --- | ---: | ---: | ---: |
| Tracked files, both trials | 1,576,071,168 B | 144,338,944 B | 139,997,184 B |
| Fixture, worker state and shared object store, first trial | 1,791,176,704 B | 404,336,640 B | 399,994,880 B |
| Fixture, worker state and shared object store, second trial | 1,791,176,704 B | 411,537,408 B | 407,195,648 B |

The installed worker shared equal ranges inside different versions of the same path and completed in 190 bounded maintenance passes per trial. The runner invoked maintenance consecutively. At the default 15-minute interval, 190 scheduled passes span about 47 hours. The standalone scan is an additional research pass. The different directory path lengths affected SQLite queue size. FIEMAP accounting excludes inline data and filesystem tree metadata. These are file-data allocation measurements, not whole-device measurements. Both trials ran concurrently on a shared host, so their timings do not establish a speedup. [First run](product-full-run.json) · [Repeat](product-repeat.json) · [Reproduction runner](run.py)

The [buffered worker](buffered/README.md) reached the same storage result in 75 passes across two additional trials.

The [remounted whole-volume comparison](volume/README.md) includes the Git catalog and filesystem metadata on plain and zstd-compressed devices.

## Packaged T3 browser

Across three rotated blocks of 36 clicks each, stock, busy and idle warm-open medians were 74.9, 72.9 and 74.1 ms. Their p95 values were 118.4, 103.1 and 97.8 ms. Only three busy clicks contained a complete successful partial-range kernel comparison. This small overlap sample leaves the latency effect unresolved. The browser used an offline fixture. [Raw UI trials](ui/observations.json) · [Runner](ui/overlap.py)
