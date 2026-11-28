# Linux Btrfs C, Rust, and Swift

The three optimized drivers ran directly on the same Linux host. Swift was compiled in Docker from the official `swift:6.2-jammy` image pinned by digest in the JSON. The binary used that image's Swift runtime libraries. Swift owns the 64 KiB buffered read/write loop and metadata operations. Its C header only exposes the typed FICLONE call and the Linux UTIME_OMIT constant.

`python3 bench/languages/run.py --linux-swift --pairs 6 --root <btrfs-directory>` uses `swiftc` from PATH. Each language runs three copy-first and three clone-first pairs, with language order shuffled per round. Every trial uses a fresh destination and the same synced, warm, 56-file fixture (39,944,192 bytes). Timing includes process startup, per-file fsync, and exit. The harness verifies SHA-256, size, mode, mtime, owner, group, xattr names, and source isolation after destination writes. Btrfs extent accounting checks the clone against the buffered copy.

The host was shared. Other worktree and thread-open benchmarks were active around this run. Load averages and process snapshots are recorded in the JSON. Process startup and concurrent storage activity can affect small timing differences.

| Driver | Clone median (range), ms | Copy median (range), ms | Median paired copy / clone |
|---|---:|---:|---:|
| C | 537.22 (254.61–1662.09) | 1158.18 (282.73–1745.98) | 1.59× |
| Rust | 751.08 (405.71–1472.43) | 1323.63 (212.26–9763.10) | 2.15× |
| Swift | 915.08 (87.03–1840.93) | 6713.88 (522.37–16838.26) | 8.10× |

All 36 trials passed. Clone trials shared 39,944,192 bytes each. Buffered copies shared zero bytes. The fixture hash matches the previous Linux run.

The host exposed 6 logical CPUs. One-minute load was 15.51 before fixture preparation and 16.00 after the final trial. A thread-open benchmark was observed during measurement. A separate thread-open run was active at the final snapshot.
