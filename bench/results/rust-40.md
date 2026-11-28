# Forty independently edited worktrees

Each row gives the median final allocation across four paired trials of stock Git and Anton. Every trial had 40 worktrees. Each checkout started with measured native sharing, then received an append to two tracked files. The final allocation includes the source repository, private seed, worktrees and local state. All 640 Anton checkouts hit the prepared seed. Each checkout passed a content digest and independent-edit checks.

| Filesystem | Files per checkout | Checkout payload | Git | Anton | Git / Anton |
| --- | ---: | ---: | ---: | ---: | ---: |
| Btrfs | 16 | 8 MiB | 336.81 MiB | 24.87 MiB | 13.55× |
| APFS | 16 | 8 MiB | 346.59 MiB | 38.63 MiB | 8.97× |
| APFS | 16 | 32 MiB | 1,354.63 MiB | 180.19 MiB | 7.52× |
| APFS | 128 | 16 MiB | 685.54 MiB | 65.35 MiB | 10.49× |

Btrfs measurements count unique unencoded file-data extents, excluding filesystem metadata. APFS measurements use allocation on a private volume, including metadata. Compare each configuration with stock Git on the same filesystem. The file count, number of edited files and write granularity affect the result. These workloads started at one commit and used synthetic random contents. The packaged T3 reference benchmark used four divergent revisions. [T3 background benchmark](t3-linux-background.json)

Run `bench/worktree_io.py` using the parameters in each JSON. The records include the Git version, native binary checksum, individual creation times, worktree-level allocation checks, and edits. On the 8 MiB fixture median creation was 35.5 ms with Git and 24.7 ms with Anton on Btrfs. Mac creation was 21.4 and 69.7 ms, respectively. [Btrfs 8 MiB](rust-40-btrfs.json) · [APFS 8 MiB](rust-40-apfs.json) · [APFS 32 MiB](rust-40-apfs-32mib.json) · [APFS 16 MiB](rust-40-apfs-128-files.json)
