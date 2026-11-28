# Packaged T3 navigation during Btrfs maintenance

Milliseconds from sidebar click to the first frame showing the final transcript message. Values are median / nearest-rank p95. Each comparison matches profile, wave and click position across the three arms.

| Click positions | n per arm | Stock | Busy worker | Idle worker |
|---|---:|---:|---:|---:|
| All measured clicks | 36 | 75.6 / 146.1 | 74.4 / 88.4 | 74.8 / 110.2 |
| Successful dedup inside busy click | 13 | 77.5 / 118.3 | 78.3 / 85.2 | 70.3 / 88.5 |
| Idle worker running inside click | 8 | 77.9 / 237.0 | 75.2 / 88.4 | 72.4 / 88.5 |

The matched busy-click median was 0.8 ms above stock. With 13 verified overlaps, the reported p95 for this subset is the slowest observation. The data do not establish a repeatable latency change.

## Observed overlap

| Fresh profile | Arm order | Busy process overlap | Verified dedup overlap | Idle process overlap | Busy ioctl calls inside clicks |
|---:|---|---:|---:|---:|---:|
| 1 | stock, busy, idle | 9/12 | 4/12 | 3/12 | 340 |
| 2 | busy, idle, stock | 10/12 | 4/12 | 3/12 | 264 |
| 3 | idle, stock, busy | 8/12 | 5/12 | 2/12 | 321 |

Of 36 busy-arm clicks, 27 verifiably overlapped a worker process and 13 contained a complete successful dedup ioctl. Those clicks contained 925 of 1,536 successful ioctls. Nine busy passes accepted 96 MiB across three disposable backlogs. Nine idle passes accepted zero bytes and checked zero files. The idle worker ran during 8 of its 36 clicks.

Worker execution time, median / p95, was 288.4 / 1956.1 ms per busy pass and 6.6 / 20.6 ms per idle pass. The tracer observed successful CPU nice 15 and idle I/O priority settings for every invocation.

## Method and limits

- One installed packaged T3 server and browser version. Each of three disposable profiles created four worktrees through native Git via the T3 RPC. Four 80-message synthetic transcripts were opened once before measurement. Each profile tested all three arms in rotating order. No host-wide cache clearing was used.
- Both separate backlogs were present in every arm. Each held a disposable 8 MiB source and four linked copies on the same Btrfs filesystem. One backlog was drained before timing for the idle control. The busy backlog began pending. Each of three four-click waves launched one real maintain pass in the worker arms. The worker was bounded to the same production pass limits. Stock issued no maintenance. Each wave ended before the next began.
- Timing uses Chromium performance.now for the click duration D and host monotonic time for the enclosing WebDriver request [A,B]. The actual click must include [B−D,A+D]. One additional millisecond was removed from each end. For each pass, realtime syscall timestamps from strace were mapped to monotonic time using bracketing clock readings plus at least 1 ms of uncertainty. Only complete successful dedup calls strictly inside that conservative click interval count as verified dedup overlap. Monotonic ioctl intervals, accepted bytes, browser bounds and process intervals are in the raw record.
- The workload is three profiles on one Linux host with 36 clicks per arm. The traced worker includes instrumentation overhead. Long clicks have more opportunity to qualify for the overlap subset. Its matched timings describe those positions only. Percentiles from the small subsets are unstable. These results cover warm synthetic navigation during controlled bursts. Live production contention and scheduler frequency were outside the test.

## Identity and parity

- Source branch `main` at `00d06ef379ba305ec2b857addba152d115a77f4d` with a clean build-input diff. Release source manifest SHA-256 `33de67005a03bce33aeb298201d5b5a49ad241e6646d1a98cb9bdd8fd276ea97`. Worker binary SHA-256 `a845947a4b17aca8a1e84be65e0f713a1aea8613a729cb0f9990e463c93c53e9`.
- T3 `0.1.14-nightly.20261127.5345`, SHA-256 `c7af827718066e3ab1b3f060214b8983439dd6248bdb2357f074e665f79c1a07`. Browser `Chromium 158.0.8127.88 Omarchy`. All 12 T3 checkouts and all 30 backlog trees were clean and had file, mode and symlink checksum `809bee6b3bfeda84c3023d781798f8f27898364a685bacae58991941432ed602`.
- [Raw samples and syscall intervals](thread-open-overlap-btrfs.json), SHA-256 `3bf7c3dc9e76339a65a751898b143deae737c189d739b2dc6a241ca06c8aa029`. [Runner](../thread_open_overlap.py).
