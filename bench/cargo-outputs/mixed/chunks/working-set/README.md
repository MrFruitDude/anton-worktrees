# Linux page-cache prewarm for a real compiler

Prewarming the recorded page ranges with readahead suppressed cut the first rustc compile by a median **22.88 ms per pair**. All six first compiles served zero bytes through FUSE, and total FUSE payload matched on-demand reading. Including the **21.06 ms** warm-up, the median paired change was **1.87 ms faster**. Four of six trials were faster, with a range from **11.30 ms faster to 7.00 ms slower**.

The harness opens the pinned two-hop Cargo archive through a fresh read-only FUSE mount with an empty checkpoint and 12 private OverlayFS worktrees. Training and testing use the same ordinary Rust 1.99.1 compile-and-link command with an unchanged Zerocopy `--extern` dependency in a merged worktree. Every sample recreates the executable. The hashes matched, and each executable printed `98`.

The training scan used `mincore` over 205 candidate files in the selected lower tree. It saw zero resident pages before compiling. After the real compile, one file contained all 1,440 resident pages, totaling 5,895,234 bytes over 32 spans. The resulting private profile was 762 bytes. Scans served zero FUSE payload bytes. The first scan issued one FUSE open request before the kernel enabled the no-open negotiation. The warm command checks the supplied generation and host page size before replaying saved ranges. A mismatched generation was rejected with zero FUSE reads.

## Six counterbalanced fresh-mount triplets

The follow-up compared on-demand access, buffered prewarm, and the same prewarm with `POSIX_FADV_RANDOM` on the warming descriptor. It ran all six arm orders on independent FUSE mounts.

| Median per arm | On demand | Buffered prewarm | Prewarm with readahead suppressed |
| --- | ---: | ---: | ---: |
| Idle warm-up | 0 ms | 25.04 ms | 21.06 ms |
| First compiler invocation | 81.97 ms | 58.83 ms | 58.05 ms |
| Warm-up plus compiler | 81.97 ms | 83.92 ms | 79.62 ms |
| Warm-up plus compiler client CPU | 66.74 ms | 67.06 ms | 67.17 ms |
| FUSE payload during compiler | 5,895,234 B | 0 B | 0 B |
| FUSE payload during both phases | 5,895,234 B | 7,103,554 B | 5,895,234 B |
| FUSE payload read requests during both phases | 51 | 55 | 49 |
| Additional resident pages beyond the profile | 0 | 295 | 0 |

Suppressing readahead saved a median 3.48 ms of paired warm-up time and 4.42 ms across both phases compared with buffered prewarm. It fetched exactly the profiled bytes on every run, with zero missing or additional pages after compilation. Both warm commands rejected mismatched generations with zero payload reads. [Counterbalanced triplet measurements](result-exact.json)

## Original four balanced fresh-mount pairs

The initial buffered-prewarm run reduced first compiler wall time by a median 21.42 ms per pair. Warm-up plus compiler was slower in all four pairs, with a median paired cost of 2.16 ms.

| Median per arm | On demand | Prewarmed |
| --- | ---: | ---: |
| Idle warm-up | 0 ms | 23.85 ms |
| First compiler invocation | 72.23 ms | 51.03 ms |
| Warm-up plus compiler | 72.23 ms | 74.66 ms |
| Warm-up plus compiler client CPU | 64.02 ms | 64.83 ms |
| FUSE payload during compiler | 5,895,234 B | 0 B |
| FUSE payload during warm-up plus compiler | 5,895,234 B | 7,103,554 B |
| FUSE payload read requests over both phases | 51 | 55 |

Each on-demand compile reproduced the learned page set. Each prewarmed compile needed zero FUSE payload reads. Its final scan found all learned pages and 295 extra pages. The warm step requested exactly the profiled bytes, but FUSE supplied 1,208,320 additional bytes through buffered-read readahead. All overlays stayed free of native artifact files and Git statuses were clean. No decode errors were recorded.

The profile describes cache residency and can include pages brought in by readahead. The study covers one repeatable compiler invocation on one Linux host, with a fresh FUSE page cache for each trial. The archive backing-device cache was not flushed. The timings exclude the training pass, mount setup, scans and executable launch. CPU counts cover the client processes, including the rustc child processes, and exclude the FUSE daemon. The measurements do not establish reuse across different compiler inputs or longer idle windows with cache eviction.

## Skip ranges already in the cache

Use `warm-missing` on an already-mounted caller-owned read-only FUSE tree when some profiled pages may still be resident.

```sh
anton-working-set-study warm-missing "$LOWER_TREE_TARGET" "$GENERATION" "$PROFILE_FILE"
```

The command suppresses readahead and uses `mincore` to skip userspace reads of pages already in cache. On unsupported filesystems or a failed residency query, it issues the same reads as `warm-exact`. Its reported byte count is the logical profile size. The supervisor continues to use `warm-exact`. [Resident-page qualification](resident/README.md)

## Reproduce

Build the sibling checkpoint packer and FUSE mount, plus this crate's `anton-working-set-study`. Use the pinned private inventory and matching actual Cargo archive. The runner needs Linux FUSE, OverlayFS, unshare, Git and the matching toolchain.

```sh
python3 -B run.py --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --tool "$CHECKPOINT_PACKER" --mount-binary "$CHECKPOINT_MOUNT" \
  --study "$WORKING_SET_TOOL" --rustc "$(rustup which rustc)" \
  --scratch "$SCRATCH" --output "$OUTPUT" --include-exact
```

Omit `--include-exact` to run the original two-arm comparison. The original data records the runner and binary hashes from before the follow-up.

[Original paired measurements and controls](result.json) · [Runner](run.py) · [Compiler read study](../compiler-reads/README.md)
