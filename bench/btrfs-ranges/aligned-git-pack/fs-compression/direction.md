# Build the Git pack from the working files

Reversing which file supplies the shared disk blocks reduced retained space and kept working-file reads as contiguous as ordinary worktree sharing. Git paid more to read its pack from a cold cache. Both layouts produced byte-identical Git packs, indexes and object contents on the qualification fixture. The experiment uses Rust and ordinary Git on Btrfs. [Writer and physical checks](../checks/clone-layout/README.md)

![Retained space and device I/O for ordinary sharing and both directions of Git pack sharing](direction.png)

## Full public T3 source

Two reversed sequences used six fresh Btrfs devices with zstd compression. Each guest held the complete public T3 snapshot, its Git object database and four linked worktrees. The aligned routes selected the same 230 blobs from 6,001 tracked paths. All routes used native in-place strict pack indexing. MB denotes 1,000,000 bytes.

| Route | Retained MB, trials 1 / 2 | Device writes, MB | Device reads, MB |
| --- | ---: | ---: | ---: |
| Ordinary worktree sharing | 135.11 / 135.00 | 388.12 / 387.78 | 0 / 0 |
| Pack supplies blocks to worktrees | 130.81 / 130.71 | 408.06 / 408.78 | 0 / 0 |
| Worktree supplies blocks to pack | **120.43 / 120.75** | **374.38 / 374.99** | 69.87 / 69.87 |

The reverse layout saved 10.6% to 10.9% over ordinary sharing. Fewer writes came with 14.5% to 14.7% more combined I/O. Git created the four worktrees in 4.18 and 3.64 s with the reverse layout, versus 4.17 and 3.68 s with ordinary sharing. Every checkout matched the native Git object IDs and modes, and every isolated edit and strict fsck passed. A separate stock run retained 307.56 MB on the same workload. [First order](full/direct.json) · [Reverse order](full/direct-reverse.json) · [Stock reference and accounting method](full/README.md)

## Open files and read packed Git objects

On the eight largest TypeScript blobs, the source and twelve linked worktrees retained 2.75 MB with ordinary sharing, 2.24 MB with forward sharing and 1.98 MB with reverse sharing, using the median of two orders. Earlier independent stock runs retained 18.17 MB. The two reversed orders each used fresh volumes. [Direct Rust trials](direct.json) · [Independent physical reconstruction](rebuilt.json) · [Stock reference](README.md)

The harness verified that the pack and worktree file pages had left the guest page cache before each read. It then opened the eight regular files normally, or used native Git to read the same eight objects in a single batch. Every result matched the source SHA-256. The fixture's mounted metadata and Git index remained warm. The counters describe virtual-device traffic. Host page-cache state and storage hardware affect elapsed time. [Cold Git and file reads](object-reads.json) · [Stock and forward file-read controls](cold-reads.json) · [Probe](cold_read.py)

| Reading all eight blobs | Ordinary sharing | Pack supplies blocks | Worktree supplies blocks |
| --- | ---: | ---: | ---: |
| Cold worktree device reads | 8 ops, 1.27 MB | 100 ops, 3.53 MB | 8 ops, 1.27 MB |
| Cold Git object device reads | 5 ops, 0.97 MB | 8 ops, 1.28 MB | 231 ops, 4.23 MB |
| Warm device reads through either path | 0 | 0 | 0 |

All six cold worktree samples and all four cold Git object samples per route gave the same respective device counts. The reverse layout makes the eight files cheaper to read than the earlier forward layout and fragments the pack. The close cold Git wall times in this virtual machine do not establish a hardware latency guarantee.

## Packaged T3

T3 nightly .5452 created twelve worktrees through its normal Linux checkout RPC in each of six private profiles. All 72 checkouts passed native status, file, mode, index and independent edit checks. All 96 browser thread opens reached the expected transcript. The host served one sequence in each order. Whole-volume accounting comes from the separate guest trials above. [Profile data](t3/direct.json) · [T3 method and measurement boundaries](t3/README.md)

| Route | All 12 creates + first status | Charged lifecycle | Median warm thread open |
| --- | ---: | ---: | ---: |
| Stock | 1.94 / 1.84 s | 7.61 / 6.54 s | 74.8 / 87.5 ms |
| Ordinary sharing | 2.40 / 2.47 s | 7.17 / 8.79 s | 86.6 / 72.7 ms |
| Worktree supplies blocks to pack | 1.78 / 1.88 s | 6.28 / 6.47 s | 77.5 / 73.2 ms |

The reverse layout finished the charged lifecycle sooner in both blocks. Checkout and warm browser results changed order against stock. The workload used eight selected files and two profiles per route. The stock results do not establish a speed advantage over T3's macOS cache.

A subsequent writer verifies the staged pack directly. In two full-source trials it reduced the extra device reads from 69.87 to 46.00 MB. [Readback results and new T3 profiles](readback.md)

## Reproduce

Build the Rust writer, then use the commands in the [eight-file runner](README.md) and the [full-source runner](full/README.md). For the eight-file run, add `--direction direct --object-reads`. For the complete tree, add `--compare-direction` and repeat with `--reverse` on a fresh output path. For packaged T3, add `--compare-layout` to the [T3 runner](t3/run.py).

The writer accepts `--bind-map --clone-layout output.pack inputs.tsv`. Build in disposable same-filesystem storage and index the resulting file by pathname with `git index-pack --strict output.pack`. Installation in the harness moves that inode and its generated index into the test repository. Piping the pack through stdin can create another physical copy. The format, transfer-size and repack tradeoffs of the earlier aligned encoding still apply. [Native Git transport](README.md)
