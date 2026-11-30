# Reading ahead inside a packaged T3 checkout

On the full public T3 source fixture, issuing parallel reads while Git refreshed a new index reduced the median warm create plus first external status by **789 ms and 470 ms** against the released RC7 in two reversed blocks. Stock Git was faster in block 1 and slower in block 2. This experiment used the official Linux x86-64 T3 .5465 package, Git 2.56.0 and Btrfs. [Per-request results](results.json) · [T3 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261130.5465)

| Route | Median warm create RPC, blocks 1 / 2 | Median warm create + first status, blocks 1 / 2 | Cold create + first status, blocks 1 / 2 |
| --- | ---: | ---: | ---: |
| Stock Git | 1,075 / 1,371 ms | 1,087 / 1,450 ms | 1,013 / 1,091 ms |
| Released RC7 | 2,105 / 1,771 ms | 2,124 / 1,783 ms | 1,062 / 1,038 ms |
| RC7 with concurrent reads | 1,313 / 1,300 ms | 1,335 / 1,313 ms | 1,187 / 1,057 ms |

Each profile sent four authenticated create-worktree requests over one persistent WebSocket. Requests 2 through 4 measured prepared checkouts. The two managed routes hit all 12 repeat requests between them. All 24 worktrees matched the expected branch, commit, tracked modes and content. Each profile passed an isolated edit, Git status and restore. Every one of the six warm candidate requests read 6,001 files and 114,354,961 logical bytes alongside the foreground Git process. External status took a median 13 to 23 ms on the two managed routes. The guest study measures device reads, writes and CPU separately. [Device measurements](../README.md)

An independent holdout ran the exact same candidate executable with its read workers enabled or disabled. Across 16 verified worktrees, the median warm create plus first status fell from 1,875 to 1,227 ms and from 1,931 to 1,121 ms. Both enabled profiles read all 6,001 files on each of their three warm requests. Both disabled profiles performed zero helper reads. This removes the compiler and release-build difference from that comparison. Run the harness with `--same-binary` to repeat it. [Same executable, reversed order](same-binary.json)

The candidate uses the RC7 source from commit `38746761fb885b465e1df94e111166f3e50d8563`. A successful seeded checkout creates a receipt in a private benchmark directory. Only the first foreground `git update-index -q --refresh --force-write-index` for that checkout consumes it. The original Git process performs its full update while four workers read the checkout's files. The helper skips a private `GIT_INDEX_FILE` and joins the readers before returning. Recording no receipt skips the reads. The native-required Rust suite passed all 35 tests on this candidate build on Btrfs. The experimental read path was exercised separately by the packaged T3 runs. This research adapter is Linux-only and uses a private trial directory. Shipping it would also require testing process signals, aborted refreshes, expired receipts and CPU under concurrent agent workloads. [Research adapter](first_refresh.rs) · [RC7 dispatch change](dispatch.patch)

T3 has no built-in fast checkout capability on this Linux host. Profiles used a private HOME, RC7's installed Git adapter, and the normal Git and T3 binaries. The released baseline is the downloaded GNU build. The candidate is a local release build, with its digest in the observations. Warm preparation was timed separately and varied from 0.58 to 4.82 s across the four managed profiles. This study measured create and first status on a shared Linux host. Host load varied, and app device I/O, browser latency and cold boot are outside its scope.

## Reproduce

In a clean RC7 source checkout, copy this directory's `first_refresh.rs` to `src` and copy the adjacent `prefetch.rs` to `bench/btrfs-ranges/worker-cost/status-prefetch/prefetch.rs`. Apply the dispatch patch and build with `cargo build --release --locked --bin strata-worktrees`. Run `python3 run.py --help` here for the pinned T3 executable, released RC7, candidate, bundle, private Btrfs scratch and output arguments. [Runner](run.py)

A [full-source browser trial](ui/README.md) recorded 24 warm clicks. Startup failures prevented a candidate latency comparison.
