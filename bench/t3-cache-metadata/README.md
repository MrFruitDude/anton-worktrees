# T3 checkout cache on APFS

A Rust prototype cut the space for T3’s private Git index and directory list by **60%**. Across four complete worktrees this saved **0.38 MiB out of 412.32 MiB**. Reading filesystem metadata in batches also cut server CPU per cache restore by **54%**. Repeat checkout took **214 ms**, compared with **204 ms** for T3’s native cache. The upstream integration remains experimental.

![Measured storage, server CPU, and checkout through first status](comparison.png)

## What changed

Rust reads regular-file metadata a directory at a time with `getattrlistbulk`. It matches exact names, checks the file type and fills a private copy of T3’s parsed Git index. Missing names, symlinks, unsupported attributes and collisions go through T3’s original implementation. T3 still checks the source checksum and writes the final index atomically. A bounded, single-entry memory cache reuses parsed paths only when freshly read index bytes match exactly. The Rust output matched all 60,010 `lstat` fields on the public fixture and produced byte-identical complete indexes in differential restores. [Field controls](results/rebuilt-fields.json) · [Complete-index comparison](results/parity.json)

A separate Rust writer compresses private metadata in 64 KiB zlib chunks and writes an APFS compressed file directly. It reopens the file and compares its decoded bytes to the input before publication. Git, Node and normal file reads use the same logical bytes. The regular files in a worktree still use T3’s existing clone operation. The writer declines files outside its size bounds and data that would save less than one block. [Writer](tools/write.rs) · [Boundary, incompressible-data, edit and collision tests](results/direct-controls.json)

## Storage and disk traffic

An M1 Mac mini replayed the two files captured from a real native T3 cache. Each of six blocks used all three formats on separate APFS images, in all six possible orders. Figures are medians. Allocation is the change in container use after remount. Writes include creation and a volume flush. The first read followed another remount and can still benefit from cached backing-image pages. The counters measure virtual device traffic. [All 18 images](results/direct-pairs.json)

| Two cache files | Plain | Rewrite with ditto | Direct Rust write |
| --- | ---: | ---: | ---: |
| Retained KiB | 740 | 308 | **296** |
| Device KiB written | 804 | 1,112 | **360** |
| Device KiB on first read | 740 | 308 | **296** |
| First-read operations | 3 | 7 | 8 |
| Creation CPU | 0.74 ms | 27.93 ms | 9.46 ms |
| First read | 2.02 ms | 2.58 ms | 2.82 ms |
| Warm read | 0.068 ms | 0.079 ms | 0.076 ms |

Six further images ran the actual app checkout path through Git setup, one cache miss, three verified hits, file reads and native status. They contained the source repository, its Git object store, all four worktrees and the T3 checkout cache. The disposable home and the app’s SQLite database lived outside the measured volume. In both trial orders direct writing saved space, **324 KiB** and **452 KiB**. During the app and verification phase, device writes reversed direction with trial order. Reads were within 4 KiB in the first pair and 17.1 MiB higher with direct writing in the second. [Remounted volumes, CPU and device counters](results/application-volume.json) · [Measured M1 builds](results/mini-volume-builds.json)

## Checkout and thread latency

Both arms ran the same JavaScript and assets extracted from the published Apple Silicon T3 nightly `.5413`, under the same Node executable. The control added measurement calls. These runs exercised the real T3 service, authenticated RPC and Chromium UI. The distributed executable itself was qualified in an [earlier comparison](../results/checkout-macos-rc4-5413/README.md).

Four blocks alternated order on an M4 Max MacBook. Each arm had four fresh profiles, 12 measured repeat creates and 64 warm browser clicks. The public T3 fixture contained 6,001 tracked files and 114,354,961 bytes. Every repeat shared all 6,001 file streams with its cache. The harness checked the branch, HEAD, contents, clean status, a user edit and peer isolation. [Raw repeat and browser measurements](results/corrected.json) · [Measured M4 builds](results/macbook-repeat-builds.json)

| Median | Native T3 cache | Batched metadata and direct write |
| --- | ---: | ---: |
| Server CPU inside cache transaction | 180.9 ms | **83.1 ms** |
| Wall time inside cache transaction | 111.1 ms | **100.9 ms** |
| Entire repeat-create RPC | **203.6 ms** | 214.1 ms |
| First read of a 25,554-byte source file | 0.29 ms | 0.27 ms |
| First external Git status | 26.2 ms | 24.2 ms |
| Create, first read and first status together | **230.7 ms** | 238.8 ms |
| Warm thread open, median / p95 | 31.0 / 38.4 ms | 29.9 / 38.3 ms |

Server CPU includes Node and its worker threads inside the measured interval. It excludes Git child-process CPU and the rest of the request. Direct writing lost on full create time in all four paired block medians. A separate four-block attempt to overlap a speculative clone with registration also produced similar total latency, 194.0 ms native and 195.4 ms speculative. [Batched directory reads](results/bulk-pairs.json) · [Speculative staging](results/overlap.json) · [No-overwrite controls](results/exclusive.json) · [Five-arm comparison](results/extra-complete.json)

## Git edit detection

The tested T3 cache can hand Git clone timestamps that make a same-size edit invisible when a tool restores the file’s exact mtime. We tried dating the populated worktree index early enough for Git to verify file contents. T3’s normal forced refresh replaced that index before returning. A second variant kept the early index when the cache hit succeeded and the timestamp survived. The timestamp is a performance hint to Git. A later native index write can replace it.

On a 131-file fixture the first external status ran immediately after editing two files. Each route had twelve warm checkouts and 24 edits. The independent Git index detected every edit. Peers kept their original bytes, and all edited trees restored cleanly. The two overrides were each applied only to the status command. [Small-fixture raw records](results/small-edits.json)

| Route | Default Git | `core.trustctime=false` | `core.checkStat=minimal` |
| --- | ---: | ---: | ---: |
| Ordinary Git through T3 | 24/24 | 24/24 | 24/24 |
| Native T3 cache | 0/24 | 0/24 | 0/24 |
| Early index followed by T3 refresh | 0/24 | 0/24 | 0/24 |
| Early index retained at handoff | **24/24** | **24/24** | **24/24** |

The larger fixture illustrates why the small control matters. T3’s immediate refresh variant appeared to detect 24/24 large-fixture edits, but those edits occurred in a later timestamp second. The same algorithm missed all 24 on the smaller fixture. The larger native control detected 12/24 and batching alone detected 18/24. [6,001-file edit records](results/edit-runs.json)

Retaining the index made the repeat-create RPC faster in all four paired blocks on the large fixture, **190 to 172 ms**. The first external status then took **1,561 ms versus 26 ms**. All twelve retained worktree indexes were compressed before that status and ordinary uncompressed indexes afterwards. Median warm thread opens were 30.8 ms on both routes. The older timestamp also changes metadata visible to tools. These probes cover isolated creation and the first status. Concurrent Git writers can race T3’s existing index rename. [Full handoff measurements](results/handoff.json)

## Using Git’s own file monitor

With monitoring already enabled, a follow-up kept a verified APFS copy of the cache and gave each new worktree its own Git monitor token. On the Mac mini this cut repeat checkout plus first clean status from 1.47 s to 0.55 s across two reversed pairs. The checkout request itself grew from 314 to 512 ms, and the cold cache took longer to prepare. [Actual T3 timings, browser opens and device traffic](monitor-app/README.md) · [One-command token setup](fsmonitor/one-command/README.md)

## Linux comparison

Across 48 native Git indexes on Btrfs, Git’s own version 4 format used **34% fewer logical bytes** than version 2. Both formats passed edit, stage and restore checks. Warm Git commands showed no consistent speed advantage. T3 .5413’s private cache parser accepted all tested v2 indexes and declined every v4 index. [Linux results, scope and runner](git-format/README.md)

## Reproduce

Use Apple Silicon, Homebrew Git, Node, Python and Rust. Start with an extracted [T3 .5413 Apple Silicon package](../results/checkout-macos-rc4-5413/t3-assets.json) and the [pinned public fixture builder](../results/checkout-macos-rc2/harness/build_t3_fixture.py). The builder’s output directory named `source.bundle` is the Git checkout. Use absolute paths. `$BUILD` must be a new directory. The tools use disposable profiles and images.

```sh
study="$PWD/bench/t3-cache-metadata"
python3 "$study/tools/build.py" --package "$PACKAGE" --scratch "$BUILD" --node "$NODE"
export PYTHONPATH="$BUILD:$PWD/bench"
checks="$PWD/bench/results/checkout-macos-rc4-5413/run.py"
python3 "$study/tools/run.py" --fixture-repo "$FIXTURE" --runtimes "$BUILD" \
  --scratch "$BUILD/profiles" --checks "$checks" --node "$NODE" \
  --blocks 4 --arms native direct --chromium "$CHROME" --chromedriver "$DRIVER" \
  --capture "$BUILD/captured" --output "$BUILD/latency.json"
python3 "$study/tools/volume.py" --source "$BUILD/captured" --scratch "$BUILD/profiles" \
  --library "$BUILD/direct.dylib" --output "$BUILD/metadata-volumes.json"
python3 "$study/tools/app_volume.py" --runtimes "$BUILD" --scratch "$BUILD/profiles" \
  --fixture-repo "$FIXTURE" --node "$NODE" --checks "$checks" --output "$BUILD/app-volumes.json"
python3 "$study/tools/small_edits.py" --runtimes "$BUILD" --scratch "$BUILD/profiles" \
  --probe "$BUILD/edit_base.py" --node "$NODE" --output "$BUILD/small-edits.json"
```

The checked-in builder limits trie depth, explicitly rejects repeated directory entries and uses a private staging directory for compression. The initial diagnostic runs predate these refinements. The [source delta](tools/initial.patch) reconstructs the early version in a separate copy of the study. The paired repeat and complete-volume runs include the refinements. A final cleanup change preserves successful publication and ordinary write fallback when removal of the temporary folder fails. The [cleanup tests](results/cleanup.json) inject both failure outcomes. [Final app smoke](results/final-smoke.json) · [Missing writer fallback](results/final-fallback.json) · [Final M1 build hashes](results/mini-final-builds.json) · [Chart script](chart.py)
