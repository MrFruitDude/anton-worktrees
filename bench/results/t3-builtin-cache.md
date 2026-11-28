# Packaged T3 fast checkout versus Anton on APFS

![Time and storage on the public T3 server corpus](../figures/t3-native-cache.png)

**The tested Anton RC lost to native T3 on confirmed warm creation in all nine paired Mac blocks.** Anton took 1.54× as long on the 8 MiB fixture and 2.04× as long on the public T3 server-source fixture. Cache-inclusive file storage was effectively tied after four identical checkouts. After the two sibling revisions, Anton occupied 2.24× and 2.33× as much file data, respectively. Warm browser-open medians differed by about 1 ms or less across the three arms on each corpus.

## Direct timing comparison

All times are milliseconds, median / nearest-rank p95. Each arm used the same corpus and packaged T3 nightly `0.1.14-nightly.20261127.5345` on the same physical MacBook. The warm main columns count only native-cache and Anton creates with every regular file verified as a full clone of its cached counterpart. Stock uses the matching positions. First status is the first Git status the harness requested after each create RPC returned. Each worktree destination was absent before the create.

| Corpus | Arm | First create, empty cache | First response to observed ready cache¹ | Warm main create | First status, warm main | Warm browser open |
|---|---|---:|---:|---:|---:|---:|
| 8 MiB | stock | 188.3 / 196.3 | n/a | 190.9 / 198.2 | 23.8 / 25.5 | 30.8 / 38.5 |
| 8 MiB | builtin | 202.4 / 240.5 | 28.9 / 31.7 | 166.9 / 268.5 | 11.0 / 24.1 | 30.5 / 36.6 |
| 8 MiB | anton | 240.6 / 251.5 | 102.4 / 112.5 | 257.6 / 337.8 | 23.9 / 25.3 | 30.8 / 37.0 |
| T3 server source | stock | 455.8 / 1129.9 | n/a | 412.8 / 945.0 | 113.4 / 177.0 | 30.9 / 39.9 |
| T3 server source | builtin | 491.6 / 759.9 | 155.1 / 194.3 | 480.6 / 582.3 | 29.6 / 55.5 | 31.9 / 35.9 |
| T3 server source | anton | 1001.4 / 1305.8 | 891.8 / 908.4 | 978.9 / 1070.2 | 29.5 / 159.0 | 31.7 / 39.4 |

Each arm had 18 warm main creates for the synthetic corpus and 9 for the public corpus. Its nearest-rank create p95 is the sample maximum in both cases. Stock had the fastest median warm create on the public corpus, with a slower first status than either cached arm. Dividing Anton’s within-block median by T3’s gave 1.10× to 1.61× across all six synthetic orders and 1.85× to 3.28× across the three source-corpus orders.

¹ Includes the first external status check. T3 builds asynchronously after the first create. Anton took its native fallback on the first create, then the harness explicitly invoked its production warm command. Time to the next scheduled maintenance run is excluded.

## Browser first opens

Each profile opened four distinct threads once before the warm clicks. Each cell is median / nearest-rank p95 in milliseconds.

| Corpus | First opens per arm | Stock | T3 native | Anton |
|---|---:|---:|---:|---:|
| 8 MiB | 24 | 81.4 / 304.4 | 72.0 / 249.2 | 72.2 / 246.1 |
| T3 server source | 12 | 115.1 / 415.1 | 273.3 / 528.2 | 119.9 / 339.4 |

The source-corpus first-open results cover three profiles per arm. Browser measurements include the sidebar click through the first displayed frame containing the final transcript message.

## Two sibling revisions

After four worktrees from main, the server created two worktrees from each of two siblings. Each sibling changed four different same-length files relative to main. T3 kept one cache and reused unchanged files on both first encounters and repeats. Anton fell back on the first encounter with each sibling, then the harness warmed the requested revision before the repeat. Confirmed hits on the repeats are the direct warm speed comparison.

| Corpus | Arm | First encounter, create | First encounter, first status | Warm repeat, create | Warm repeat, first status | Extra wait after first status per new seed |
|---|---|---:|---:|---:|---:|---:|
| 8 MiB | stock | 190.6 / 336.3 | 23.8 / 29.5 | 192.2 / 335.6 | 23.9 / 26.9 | n/a |
| 8 MiB | builtin | 179.5 / 187.9 | 9.5 / 10.2 | 183.0 / 194.0 | 9.2 / 14.2 | n/a |
| 8 MiB | anton | 244.1 / 420.4 | 23.0 / 28.8 | 251.0 / 532.2 | 23.8 / 26.9 | 77.1 / 121.6 |
| T3 server source | stock | 409.3 / 857.4 | 106.7 / 182.4 | 435.9 / 684.5 | 105.5 / 145.3 | n/a |
| T3 server source | builtin | 342.1 / 571.0 | 19.1 / 36.8 | 396.7 / 552.0 | 17.4 / 35.4 | n/a |
| T3 server source | anton | 753.3 / 898.5 | 142.1 / 173.2 | 973.1 / 1104.7 | 75.0 / 158.0 | 575.5 / 716.8 |

## Storage with caches retained

Native-volume measurements group physically identical full data streams using APFS clone IDs, with st_blocks for allocated bytes. The totals include source and checkout regular-file data and all regular files in the checkout caches. The cache columns show file allocation and file bytes immediately reclaimable, reported by APFS ATTR_CMNEXT_PRIVATESIZE. Directory and Git metadata are included separately in the whole-volume check.

| Corpus | Arm | Four identical trees, MiB | Eight trees with siblings, MiB | Cache files allocated after eight, MiB | Cache private after eight, MiB | Cached revisions |
|---|---|---:|---:|---:|---:|---:|
| 8 MiB | stock | 40.000 | 72.000 | 0.000 | 0.000 | 0 |
| 8 MiB | builtin | 24.016 | 25.016 | 8.016 | 0.016 | 1 |
| 8 MiB | anton | 24.016 | 56.047 | 24.047 | 0.047 | 3 |
| T3 server source | stock | 211.367 | 380.461 | 0.000 | 0.000 | 0 |
| T3 server source | builtin | 127.031 | 127.406 | 42.484 | 0.211 | 1 |
| T3 server source | anton | 127.023 | 296.523 | 127.430 | 0.609 | 3 |

### Independent whole-volume check

One private 2 GiB APFS sparse image per arm and workload on the same Mac. The server was stopped and the image remounted before reading the final APFS container allocation. Growth includes all on-volume checkout caches, worktrees, Git data and filesystem metadata. The disposable T3 userdata directory, including its SQLite database and WAL, was on the host disk. The baseline is the provisioned repository before server startup. Timing above uses the host’s usual native data volume.

| 8 MiB fixture | Measurement, MiB | Stock | T3 native | Anton |
|---|---|---:|---:|---:|
| Four identical | Total above empty APFS volume | 49.562 | 33.547 | 33.574 |
| Four identical | Growth above provisioned repository | 32.555 | 16.539 | 16.559 |
| Eight with siblings | Total above empty APFS volume | 82.621 | 35.492 | 66.711 |
| Eight with siblings | Growth above provisioned repository | 65.027 | 17.891 | 49.113 |

## Validation and limits

- MacBook APFS used 6 fresh three-arm blocks on the deterministic 8 MiB corpus and 3 on the real source corpus. Each block used all three treatments in its recorded order. The 8 MiB corpus contained 128 regular files and a symlink. The real corpus contained 1,807 regular files totaling 40,266,972 bytes, materialized as an ordinary Git repository from the release’s apps/server/src subtree. Its Git tree was `957bd2615ee8e6d44517ad70eab1a0af215b68ee`. The real corpus is a checked-out subtree, without sparse-checkout mode.
- Every worktree had the requested branch, commit, empty porcelain status and source-matching path, content, mode and symlink digest. Every warm main create in the two cached arms shared all tracked regular files with its cache. T3 shared all but four on each sibling. Anton shared all files on each warm sibling repeat. The first creates from empty caches shared zero files with the later published cache.
- Each foreground sample includes Node startup, a WebSocket ticket and the real vcs.createWorktree response. Git status used native Git with all untracked files. T3 may run its own background status checks. Each fresh T3 and Chromium profile opened four 80-message synthetic threads once and then timed 16 warm sidebar clicks. Host caches and other host activity were uncontrolled.
- Linux Btrfs used the same packaged nightly. A fresh server accepted and returned fastWorktreeCheckout=true, omitted the native capability, created four correct worktrees and published zero cache entries. Linux is unsupported by this T3 native cloner. Its timings do not represent native-cache hits.
- Anton release build from branch `main` at `d5ba3332d14608cbfd5f58f8992c5ee53b002ea5`, source SHA-256 `33de67005a03bce33aeb298201d5b5a49ad241e6646d1a98cb9bdd8fd276ea97`. All recorded build input hashes matched that Git commit. Mac binary `9c701270a530e753f7f1191409099cd15a7837b15ed44bc5e7caf316a4bd6f22`, T3 binary `eff9499d525851a752da4cae75ddea507166ddc93c01b4536f6151a6d40851dd`. Both Mac comparisons used the same binaries. The 8 MiB source checkout digest was `809bee6b3bfeda84c3023d781798f8f27898364a685bacae58991941432ed602`, and the source corpus digest was `103170a583a5904837e47ab01d94cae33d0fece2ad474a1dacd52f5aa7624507`.

## Reproduction

Issue a disposable T3 token with orchestration:read, settings:write, filesystem:read and source-control:write. Read server.getSettings, call server.updateSettings with `{"patch":{"fastWorktreeCheckout":true}}`, then read the value back. Confirm the environment advertises the capability. Use the normal `vcs.createWorktree` RPC on a full checkout. On macOS the first create asynchronously publishes `caches/worktree-checkouts/<bucket>/<tree>-<fingerprint>/` below the disposable base directory. Verify a subsequent cache hit by comparing the checkout and cache files’ APFS clone IDs.

For the public corpus, archive the pinned T3 Git tree at `HEAD:apps/server/src`, initialize a local repository on main and commit the files. Verify its root tree equals the subtree hash above. Supply that repository to the runner with `--fixture-repo`. Use `--mixed` for the eight-tree sequence, and `--private-volume --blocks 1` for the whole-volume check. [Runner](../t3_builtin_cache.py).

The pinned implementation defines the boolean default, Darwin-only cloner and asynchronous cache schedule. [Settings schema](https://github.com/pingdotgg/t3code/blob/4c72563d949f4aa022c7b10e5c2fea3464e17a9d/packages/contracts/src/settings.ts#L1423), [native cloner](https://github.com/pingdotgg/t3code/blob/4c72563d949f4aa022c7b10e5c2fea3464e17a9d/apps/server/src/vcs/CheckoutCloner.ts), [cache implementation](https://github.com/pingdotgg/t3code/blob/4c72563d949f4aa022c7b10e5c2fea3464e17a9d/apps/server/src/vcs/worktreeCheckoutCache.ts).

## Raw records

- [mac](t3-builtin-cache-mac.json), SHA-256 `d98f3e3c2b7056b4995c34922c6afdb847ff7b40488bc408343b45a6c9a30a44`.
- [source](t3-builtin-cache-source.json), SHA-256 `f543536f4e09d44214d82187fa21159007549a25aa53725c4c1fe483cb2e5622`.
- [volume-same](t3-builtin-cache-volume-same.json), SHA-256 `143ef13761ff99ab948bf20221c0b068b1fcea346b4b0ba1fa2c741566d6ad4f`.
- [volume-mixed](t3-builtin-cache-volume-mixed.json), SHA-256 `4d9c17abd5b8aa45c73f926dbeaa944293c4c555fe8d0b3cb76926eccd9f113d`.
- [linux](t3-builtin-cache-linux.json), SHA-256 `162073d383fa678cc37bdfd7fdfeb0a2196326ab6e6ce17ffef4396cd3ec4085`.
- [Native timing runner patch](t3-builtin-cache-native-runner.patch). Applying this patch to the current runner reproduces the exact script used for native timing and Linux qualification. The final runner isolates T3 user data during remounted-volume measurement and retries eject by its private image device.
