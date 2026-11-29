# Two-worker APFS checkout preparation

Using two workers to apply ordinary checkout metadata cut median standalone creation from **340 to 281 ms** on 6,001 public T3 source files. It won all six matched pairs. In the packaged T3 app the two Anton builds took **1,590 and 1,587 ms**, versus **281 ms** with T3’s built-in cache. The order of the two Anton builds reversed between the two blocks. The experiment stays out of the package.

## Standalone Git worktrees

| Warmed checkout, median ms | Git | Anton alpha.3 | Two workers |
| --- | ---: | ---: | ---: |
| Source, create | 389 | 340 | 281 |
| Source, first status | 471 | 1,092 | 1,078 |
| Source, create + first status | 865 | 1,428 | 1,364 |
| Source, creation CPU | 2,440 | 338 | 351 |
| 128 files, create | 46 | 46 | 45 |
| 128 files, create + first status | 81 | 135 | 132 |

Each workload ran six blocks with all six orders of the three arms. The 6,001-file fixture contained 114,354,961 bytes. The 128-file fixture contained 16 MiB and stayed on the serial path. A single preparatory warm per Anton build took 4.82 / 4.83 s on the source and 223 / 219 ms on the smaller fixture. The timings exclude that warm. The totals use per-request sums. Summed process CPU can exceed elapsed time. [Source samples](source.json) · [Small fixture samples](small.json)

The candidate opens the parent directory first. For trees with at least 1,024 entries, it can assign independent directories to a second worker. Both workers finish before publication or cleanup. Every checked-out file keeps ordinary bytes and its Git mode. The initial stat-cache policy matches alpha.3. Across the two workloads we verified 36 manifests, both siblings' independence from the edit, HEAD and ORIG_HEAD, clean then dirty Git status, and all 24 expected seed hits. The native Mac test suite passed 29 tests with one ignored. [Patch against alpha.3](parallel.patch)

## Packaged T3

| Median milliseconds | Stock Git | T3 cache | Anton alpha.3 | Two workers |
| --- | ---: | ---: | ---: | ---: |
| Repeat worktree request | 1,117 | 281 | 1,590 | 1,587 |
| Request + first external status | 1,189 | 307 | 1,615 | 1,613 |
| First request, each profile | 1,155 / 839 | 1,283 / 595 | 1,153 / 1,094 | 737 / 1,149 |
| First response to cache observed, each profile | n/a | 31 / 484 | 4,967 / 5,776 | 5,474 / 5,033 |

Nightly .5413 ran four creates in each of eight fresh profiles. Two blocks reversed all four arms. The first request had no cache. Every repeat in the three cache arms shared all 6,001 tracked files with the cache. Both Anton builds used 254.6 MiB of distinct regular-file data across source, cache and four worktrees. T3’s cache used 366.0 MiB and ordinary Git used 608.8 MiB. This accounting excludes filesystem metadata. The RPC includes work T3 performs after standalone creation. Browser navigation and attributed device traffic were outside this trial. [All 32 RPCs, manifests, cache observations and edit controls](rpc.json)

A separate control through the same packaged T3 binary used the two-worker adapter for 12 repeat worktrees over two disposable APFS volumes. Git detected **24 of 24** same-length edits with the original modification time restored. A fresh alternate Git index detected the same 24 edits. All peers retained their contents and all restored files were clean. [Edit probes](edit-parallel.json) · [Stock, built-in and released controls](../apfs-native-source-sharing/edit-detection/README.md)

## Reproduce

Build stock alpha.3 from tag `v0.3.0-alpha.3`. Build a second copy with `parallel.patch` applied. Match the pinned 6,001-file tree with the [fixture builder](../results/checkout-macos-rc2/harness/build_t3_fixture.py). From a disposable checkout of the benchmark sources, apply `cli.patch` for the same single warm. These shell variables refer to absolute local paths. Use a new APFS scratch directory.

```sh
git apply bench/checkout-parallel-apfs/cli.patch
git -C "$FIXTURE" archive --format=tar.gz -o "$SCRATCH/t3-source.tgz" HEAD
for workload in small source; do
  python3 bench/results/checkout-macos-rc2/harness/cli_bench.py "$SCRATCH" bench "$workload" \
    --rounds 6 --rc1 "$BASELINE" --candidate "$CANDIDATE" --out "$SCRATCH/$workload.json"
done
PYTHONPATH=bench python3 bench/checkout-parallel-apfs/rpc.py \
  --checks bench/results/checkout-macos-rc4-5413/run.py --fixture-repo "$FIXTURE" \
  --t3 "$T3" --scratch "$SCRATCH" --node /opt/homebrew/bin/node \
  --baseline "$BASELINE" --candidate "$CANDIDATE" --output "$SCRATCH/rpc.json"
```

The preserved-timestamp probe uses the existing [edit-detection procedure](../apfs-native-source-sharing/edit-detection/README.md) with the candidate in place of alpha.3. The [digest patch](edit.patch) records the measured binary. For a local rebuild, set the probe’s expected digest to the SHA-256 of the local candidate after verifying its source.
