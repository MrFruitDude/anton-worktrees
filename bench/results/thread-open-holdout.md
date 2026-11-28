# Packaged T3 holdout on native APFS and Btrfs

Each host completed four independent pairs. All 64 checkouts matched the fixture and had clean Git status. The Mac adapter hit the seed on 16 of 16 creates, including the first create in each fresh profile.

Mac creation took 60 to 77 ms longer by paired median in both orders. Warm-open medians differed by at most 2.1 ms in either direction. On Linux, both arms used native Git. The create difference changed sign in pair four, and one candidate RPC took 5.98 seconds. With 16 creates per arm, p95 is the single slowest RPC. These timings support no general foreground speedup.

## Latency

![T3 creation and thread-open measurements](../figures/t3-holdout.png)

Milliseconds, median / nearest-rank p95. Each arm per host has 16 worktree creates, 160 warm thread opens and four server restarts. The first create and first open each have four observations, so their p95 is the maximum.

| Host | Arm | Create RPC | First create | Warm thread open | First thread open | Server restart |
|---|---|---:|---:|---:|---:|---:|
| APFS | stock | 194.7 / 206.9 | 199.3 / 206.9 | 29.6 / 34.3 | 258.3 / 296.8 | 756.8 / 792.9 |
| APFS | candidate | 262.8 / 284.5 | 268.4 / 278.0 | 29.1 / 35.8 | 235.6 / 286.7 | 760.9 / 771.8 |
| Btrfs | stock | 449.5 / 1815.6 | 364.0 / 428.8 | 96.4 / 158.4 | 1306.2 / 1893.5 | 2889.4 / 3179.3 |
| Btrfs | candidate | 405.2 / 5977.3 | 384.3 / 430.1 | 97.6 / 149.2 | 1053.2 / 1395.9 | 2669.6 / 4189.7 |

## Trial order

Each cell shows candidate median minus stock median within one pair, in milliseconds. Negative values favor the candidate. Each create median uses four RPCs and each warm-open median uses 40 clicks.

| Host | Pair | First arm | Create difference | Warm-open difference |
|---|---:|---|---:|---:|
| APFS | 1 | stock | +73.0 | -0.1 |
| APFS | 2 | stock | +76.9 | -0.9 |
| APFS | 3 | candidate | +59.6 | +2.1 |
| APFS | 4 | candidate | +59.9 | -0.8 |
| Btrfs | 1 | candidate | -60.2 | +2.3 |
| Btrfs | 2 | stock | -49.1 | +3.4 |
| Btrfs | 3 | candidate | -112.2 | +0.6 |
| Btrfs | 4 | stock | +371.7 | +4.3 |

## Linux maintenance

Both arms used native Git for the foreground create. In the candidate arm, the registered worker ran after all four RPCs and finished before the browser started. Worker time per four-worktree profile was **574.0 / 788.7 ms** for active passes, **7.7 / 14.1 ms** for the final idle pass, and **584.5 / 797.2 ms** combined. Each statistic uses four profiles. Monotonic timestamps in the raw results verify zero overlap with foreground RPCs or browser timing.

| Pair | Active passes | Active ms | Idle ms | Accepted MiB | Shared extent rows for probe file |
|---:|---:|---:|---:|---:|---:|
| 1 | 3 | 576.3 | 14.1 | 32.0 | 5 |
| 2 | 3 | 386.2 | 6.2 | 32.0 | 5 |
| 3 | 3 | 571.8 | 6.8 | 32.0 | 5 |
| 4 | 3 | 788.7 | 8.5 | 32.0 | 5 |

Accepted MiB count the bytes accepted by the kernel dedup operation. FIEMAP sampled one tracked file across the five copies. Neither measure estimates whole-volume savings.

## Conditions and identity

- Branch `main`, Git head `08b7c4b0855b68649fd5de959baa0b37c2fc6570`, release profile. Both native builds used `cargo build --release --locked --offline` against the same frozen inputs. The saved patch reapplied cleanly to that head and reproduced the source manifest byte-for-byte.
- Source SHA-256 `c32c24626fd85d690cfa844886780b0315da6268bc48e6b3c4e57c75c91c4407`, computed over compact, sorted-key JSON mapping each build-input path to its SHA-256. Patch SHA-256 `65fdeeb6a53e6ca968f078e1e18ce202df57eaaf3c13216a9e8db73ea5d74e5e`. Each raw record includes the per-file source hashes.
- The patch changes `M Cargo.lock`, `M Cargo.toml`, `M src/linux_worker.rs`, `M src/main.rs`, `M src/seed.rs`, `D  src/seed/index.rs`, `M src/seed/native.rs`, `?? src/seed/donor.rs`. The candidate keeps the blank index stats from Git read-tree. Further Linux donor changes landed in the working tree during measurement. These numbers identify the frozen build.
- APFS release binary SHA-256 `1b7ab39ce19d1d329c058a74148a1020fc14137ae870c242251966cc4d1c9398`. Simons-MacBook-Pro.local, arm64, git version 2.55.0, Google Chrome for Testing 158.0.8127.88.
- Btrfs release binary SHA-256 `7a8e0623bcf7d2911ce43c79091873ab6965e06a0ccb02fb28bb408bca9d55b4`. agenthub, x86_64, git version 2.56.0, Chromium 158.0.8127.88 Omarchy.
- Packaged T3 `0.1.14-nightly.20261127.5345` on each host. Headless Chromium exercised the packaged web client through ChromeDriver at 1440 × 1000. Each arm had a fresh T3 profile, Chromium profile, HOME, user directories, loopback server, authentication and fixture. No provider ran and no scheduled service was installed by the runner.
- Every create used the packaged `vcs.createWorktree` RPC against `main`, with `path=null` and branches `bench-0` through `bench-3`. Every target directory was absent. T3’s shared project directory was absent for the first call in each profile. Timing includes Node startup, ticket acquisition and RPC response.
- Four synthetic threads each contained 80 messages. Four initial thread opens were followed by 40 round-robin opens. The timer runs from sidebar click to the animation frame showing the unique final message. The URL was checked on every navigation. OS caches were left alone. Results apply to this 8 MiB fixture and these two machines.
- Fixture Git commit `81e76305c7610b730e8953ad31dd34498d339e4b`. All 64 checkouts returned empty porcelain status and checkout SHA-256 `809bee6b3bfeda84c3023d781798f8f27898364a685bacae58991941432ed602`. The digest covers all 128 regular files and the symlink, including paths, contents and Git file modes.
- macOS used the optional Git adapter and an explicitly warmed seed for each candidate arm. Linux used the installed default routing, native Git with a separately invoked idle worker. Scheduling was controlled for timing. No production service timer or interactive desktop workflow was measured.

No browser samples were taken from either earlier build snapshot.

## Evidence

- [apfs.json](thread-open-holdout-apfs.json), SHA-256 `79fc221906fe8cdf13e9c85fc807b3d432ee7a3c90f7aa213924fe1fb94abe7a`.
- [btrfs.json](thread-open-holdout-btrfs.json), SHA-256 `976da2909d2ed9b9b231c5a87512f4edc20f0601f2e03cd3016d1ecf17f781cf`.
- [source.patch](thread-open-holdout-source.patch), SHA-256 `65fdeeb6a53e6ca968f078e1e18ce202df57eaaf3c13216a9e8db73ea5d74e5e`.
- [Holdout runner](../thread_open_holdout.py). To reuse a raw record as build metadata, save its `source` object to a JSON file and pass the file to `--metadata` from a matching frozen source tree. The runner verifies the build-input hashes and benchmark dependencies before starting.
