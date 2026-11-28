# Page sharing in packaged T3 on APFS

![Whole-volume footprint and device writes with a cold first checkout](whole-volume.png)

**With a cold first checkout of each revision, the page prototype reduced whole-volume allocation by 5.4% and 5.9% in reversed pairs.** After staged and unstaged edits, native T3 used 194.15 MiB in each pair. The prototype used 183.70 and 182.66 MiB. Both arms included the complete private T3 profile, every checkout cache, Git objects, twelve writable trees and filesystem metadata.

The two changing files occupied **59.97 MiB** of distinct physical blocks with the prototype and **119.53 MiB** with T3. The prototype also kept four native fallback checkouts and four sealed seeds. Image-device writes increased by 13.8% and 13.7%. This workload produced a modest whole-volume saving despite the twofold reduction for those files.

**Checkout speed depended on the pair.** The prototype’s median repeat was 610 ms versus 1,045 ms with T3 in the first pair, then 389 ms versus 268 ms when order reversed. The Mac mini was busy. The data do not establish a repeatable latency advantage. Warm browser navigation medians were 46 ms for both.

## Measurements

Each arm starts with empty caches. Each of four revisions gets one first checkout followed by two repeats. Only the repeated positions contribute to the matched known-hit timings. All times use the actual packaged server.

| RPC or UI, median / nearest-rank p95 in ms | T3 built-in | Page prototype |
|---|---:|---:|
| Empty cache, first create (2 per arm) | 579.3 / 850.7 | 571.9 / 780.5 |
| First clean Git status for these creates | 93.3 / 174.7 | 30.8 / 48.7 |
| First sight of each sibling (6) | 297.2 / 1517.0 | 357.8 / 628.9 |
| First clean Git status for these creates | 40.1 / 115.3 | 83.7 / 133.4 |
| Repeated, verified cache hit (16) | 299.8 / 1343.9 | 419.3 / 873.6 |
| First clean Git status for these creates | 39.5 / 171.4 | 79.1 / 164.7 |
| All creates (24) | 303.4 / 1343.9 | 407.3 / 841.3 |
| First clean Git status for these creates | 39.5 / 171.4 | 79.8 / 133.4 |
| Browser, first open of each thread (8) | 154.5 / 526.4 | 143.4 / 401.0 |
| Browser, repeated opens (32) | 45.9 / 60.5 | 46.1 / 59.9 |

| Totals per private volume | Pair 1 built-in | Pair 1 page | Pair 2 built-in | Pair 2 page |
|---|---:|---:|---:|---:|
| Registration, ms | n/a | 126.15 | n/a | 56.89 |
| First response to first cache observed, ms | 248.48 | 238.19 | 22.94 | 122.49 |
| Post-status prepare/wait, all revisions, ms | 0.24 | 1017.07 | 0.21 | 549.77 |
| Twelve RPCs, s | 10.94 | 7.28 | 3.34 | 4.58 |
| Median repeated RPC, ms | 1044.58 | 609.71 | 268.09 | 389.38 |
| Registration, 12 creates, first status, branch checks and preparation, s | 12.93 | 10.20 | 4.10 | 6.11 |
| Separate oracle and dirty checks, s | 9.00 | 8.32 | 5.25 | 5.28 |
| Source over empty volume, MiB | 48.96 | 48.96 | 48.96 | 48.96 |
| After 12 creates and caches, MiB | 194.00 | 183.57 | 194.00 | 182.54 |
| After staged and unstaged edits, MiB | 194.15 | 183.70 | 194.15 | 182.66 |
| After browser, MiB | 198.12 | 186.82 | 197.57 | 186.12 |
| Changed-file physical union, MiB | 119.53 | 59.97 | 119.53 | 59.97 |
| Image device writes, MiB | 143.69 | 163.59 | 143.57 | 163.24 |
| Image device reads, MiB | 49.15 | 286.93 | 101.12 | 286.93 |
| One-minute load at start | 3.24 | 18.08 | 12.77 | 15.34 |
| One-minute load after creates | 9.02 | 16.87 | 10.32 | 13.04 |

## Cache preparation and integrity

- Native T3 advertised the macOS capability, accepted `fastWorktreeCheckout=true`, and returned that setting on the persistent connection. Its first checkout populated one cache asynchronously. All eleven later checkouts shared the cache’s 32 stable assets, including the first checkout on each of the three sibling revisions. The observed wait starts after first status and branch checks. Native preparation had already finished at that point in both pairs. Its elapsed work can overlap foreground work.
- The page arm used the normal release executable as the PATH Git shim, with built-in T3 caching disabled. The first request for each revision missed and completed through native Git. The harness then read the release shim’s pending request, verified its executable was `/usr/bin/git`, and passed that path and the production registry cache location to the qualifier. It prepared the first seed exactly and the subsequent three using the preceding experiment-selected revision. All eight repeats per trial emitted a release-shim seed hit and shared the 32 stable assets with a sealed cache. Builds of the shim and qualifier shared the same Rust source, release profile and lockfile.
- The four individual prepare times, in revision order, were 154, 173, 461 and 229 ms in pair one, then 98, 146, 172 and 135 ms in pair two. Each sibling callback reported 10,436,691 Git-oracle bytes, 20,480 rewritten bytes and four runs across two files. The driver manually selected the donor and triggered the warm after each first request. This trial does not qualify a scheduler or automatic donor selection.
- On the three transitions, the warmed prototype checkouts shared 2,534, 2,534 and 2,530 of 2,550 physical 4 KiB offsets across the lockfile and texture. Native T3 shared zero at those offsets. Each comparison used independent-copy, full-clone and partial-write controls. The stable-asset clone IDs, changed-file physical counts and release hit counters are recorded for both pairs.
- All 48 checkouts had clean first status, the expected revision and branch, and matched an independent native checkout for paths, bytes, type, mode, flags, ownership, ACLs, extended attributes and logical index entries. Every checkout then received a same-length edit with restored mtime and a different staged edit. Native and candidate status, index entries, unstaged binary diff and staged binary diff matched. The 12 sets of checksums were identical across all four arms.

## Scope and limits

The four Git commits exactly match the earlier public page fixture. It contains 16 MiB of stable assets, a 4,145,218-byte lockfile and a 6,291,473-byte RGB texture. Three sibling commits make small, fixed-offset changes to the two large files. The earlier direct prototype trial prepared each target before any checkout. This end-to-end trial preserves each first-use miss and charges all four preparations. The results describe this access sequence and corpus. [Original experiment and fixtures](../README.md)

Each arm got a fresh 512 MiB APFS image, a new source clone at `repo`, complete T3 private data at `profile`, and the same on-image location for candidate state at `state`. Disposable HOME, Chromium profile, server logs, reference checkouts and harness trace files were off-image in both arms. File allocation was read from the private APFS container after stopping T3 and remounting. No reported trial needed a forced eject. One preliminary arm failed its post-browser remount and was excluded. The measurement runner releases the transcript fixture’s SQLite connection before remounting.

Node acquired a ticket once per private server. One WebSocket then handled all three settings requests and all twelve checkout RPCs. The timer covers send to matching reply and excludes handshaking. Python also recorded enclosing monotonic intervals and timed the first external Git status immediately after resolving the returned path. Each RPC targeted an absent branch directory. The device window covers registration where applicable, checkout, all first statuses, branch checks and preparation. It excludes initial source provisioning, the later reference checks, and browser work. Each arm calibrated the image block driver with a 1 MiB write and flushed the volume at the measurement boundaries. Device counters describe I/O at the virtual image device. Physical SSD writes were unavailable.

After the edits, T3 restarted using the same profile. Headless Chrome navigated four actual worktrees with 80-message synthetic transcripts. The browser timer covered a sidebar click through the first frame showing the final message. Each arm got four first opens and sixteen repeats. The first create and first-open percentiles are descriptive. Each p95 based on fewer than 20 observations is the sample maximum.

The Mac mini had eight logical CPUs and shared host activity during timing, including Rust compilation and macOS services. The MacBook was already busy with simulators. Workload order was native then prototype, followed by prototype then native. Both storage comparisons agreed, while timing changed materially with run order and load.

## Evidence and reproduction

- [Every RPC, browser click, status, seed publication, device counter, clone ID, dirty-diff digest and capacity reading](raw.json)
- [Source, patches, Git, Chrome, and helper identities](build-identity.json)
- [Matched harness](holdout.py), [persistent RPC client](connection.mjs), [launcher](run.sh) and [validation and summary](summarize.py)

Export `Cargo.toml`, `Cargo.lock` and `src` from Anton commit `d5ba3332d14608cbfd5f58f8992c5ee53b002ea5` into a disposable `product` directory. Apply `adjacent.patch`, `pages.patch` and `retain-donor.patch` from the original experiment in that order. Build both binaries with `cargo build --release --locked --bins`. Stage the original experiment’s Python helpers under `apfs-multirev`, and the four hash-listed T3 browser helpers under `t3bench`. The launcher identifies the staged paths for packaged nightly `0.1.14-nightly.20261127.5345`, matching Chrome for Testing and ChromeDriver. Place the harness and persistent client in the staging root. On macOS, run `STAGING="$PWD" bash run.sh --output raw.json`. Use a fresh output path. Run `python3 summarize.py` beside the finished raw record for the matched tables and integrity checks.
