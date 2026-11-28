# Forty exact-repeat worktrees on APFS

With source, profile and cache included, 40 exact repeats used **5.54 GB with stock T3**, **585 MB with T3's built-in cache**, and **661 MB with Anton RC3**. The total was **8.38× smaller than stock with RC3** and **9.48× smaller with the built-in cache**. RC3 reached **10.86×** when counting only growth after setup.

With runtime HOME on a separate volume, 40 cold-on-demand checkouts gave 9.86× total savings for RC3. [Controlled 40-checkout repeat](isolated-home/README.md)

**Accounting scope.** These whole-volume measurements include the disposable home. A follow-up inventory found provider plugin and package caches growing during checkout runs. Differences between the recorded totals can therefore include background provider activity alongside Git, checkout-cache and filesystem allocation. On ten prepared checkouts with the runtime home on a separate volume, T3 added 31.42 MB and Anton 31.80 MB. [Matched attribution and scope](../metadata/README.md)

![Whole-volume allocation on a remounted APFS image after 40 T3 checkouts](capacity.png)

| Route | Source and profile above empty | Growth after setup | Total above empty | Stock total ÷ route total | Confirmed repeat cache hits |
|---|---:|---:|---:|---:|---:|
| Stock T3 | 165.8 MB | 5,374.8 MB | 5,540.6 MB | 1.00× | 0 |
| T3 built-in | 192.4 MB | 392.1 MB | 584.5 MB | 9.48× | 39 |
| Anton RC3 | 165.9 MB | 495.0 MB | 660.9 MB | 8.38× | 39 |

MB is decimal. Built-in reduced growth after setup by **13.71×** versus stock. RC3's final total was 13.1% larger than built-in and its growth after setup was 26.2% larger. Each cached repeat matched all 6,001 payload file clone IDs. Stock showed zero cache hits. [Exact bytes and ratios](summary.json)

Median repeat create RPCs were 2.49 s for stock, 1.18 s for built-in, and 1.91 s for RC3. The medians describe one sequential capacity run per route. Each route had one cold sample. The result covers exact-repeat checkouts at one commit, with no edits to the worktrees.

## Method

Three sequential 8 GiB disposable APFS images held the same 6,001-file public T3 source fixture on an Apple Silicon MacBook running macOS 27.2.1. Each arm created 40 linked worktrees at the exact same commit using separate branches and the normal authenticated RPC in packaged T3 `v0.1.14-nightly.20261128.5399`. Stock used the default cache-off setting. Built-in used the private T3 checkout cache. Anton used the downloaded `v0.2.0-rc.3` Git shim with T3's cache off. Both cache arms started unprepared and used one published payload for the remaining 39 creates. All 40 worktrees remained registered and present at the final measurement.

For every arm, the allocator recorded used container bytes after fresh setup and remount, after source checkout and private profile initialization without a checkout cache, and after 40 worktrees and a final remount. The incremental number subtracts the initialized source and profile. The total subtracts the empty container and includes the source checkout, Git objects, linked worktree indexes, app profile, filesystem metadata and any checkout cache. Host-side benchmark logs and sparse-image backing metadata are outside the measured container.

Each checkout passed full tracked bytes, exact regular-file permissions, Git index, branch, HEAD and clean-status checks. The harness read the cache's clone IDs once, then compared the 6,001 IDs of each newly created checkout. RC3 also recorded its native seed-hit trace. This verification grew linearly with the 40 requests. [Runner](capacity.py) · [Raw measurements](raw.json)

## Reproduce

Use the exact public archives, extracted binaries and pinned fixture described by the separate four-tree holdout. The runner requires at least 12 GiB free and writes each arm's results to durable scratch before its image is detached and removed. It keeps settings in private profiles. [Exact versions and fixture](../README.md)

```sh
python3 bench/results/checkout-macos-rc3/forty/capacity.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" \
  --anton "$ANTON_BINARY" --anton-archive "$ANTON_ARCHIVE" \
  --fixture "$FIXTURE_REPO" --scratch "$PRIVATE_APFS_SCRATCH" \
  --node /opt/homebrew/bin/node --path /opt/homebrew/bin:/usr/bin:/bin \
  --output "$OUTPUT"
```
