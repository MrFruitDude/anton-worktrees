# Forty warm-start worktrees after removing the priming checkout

With 40 confirmed warm hits per route, Anton RC3 used **635.83 MB** and T3’s built-in cache used **553.31 MB**. The earlier unprepared stock arm used **5,540.56 MB**. These are **8.71×** and **10.01×** reductions against stock, including the source, Git catalog, entire cache and filesystem metadata. The built-in result was close to the 10× boundary in this single volume. [Exact bytes and accounting](summary.json)

With runtime HOME on a separate volume, 40 cold-on-demand checkouts gave 9.86× total savings for RC3. [Controlled 40-checkout repeat](../isolated-home/README.md)

**Accounting scope.** These whole-volume measurements include the disposable home. A follow-up inventory found provider plugin and package caches growing during checkout runs. Differences between the recorded totals can therefore include background provider activity alongside Git, checkout-cache and filesystem allocation. On ten prepared checkouts with the runtime home on a separate volume, T3 added 31.42 MB and Anton 31.80 MB. [Matched attribution and scope](../../metadata/README.md)

| Route | Whole volume above empty | Added over initial source and profile | Median warm RPC | Median first status | Priming lifecycle |
| --- | ---: | ---: | ---: | ---: | ---: |
| T3 built-in | 553.31 MB | 387.45 MB | 1,027 ms | 27.7 ms | 5.14 s |
| Anton RC3 | 635.83 MB | 469.94 MB | 1,674 ms | 25.6 ms | 4.98 s |

Both sets of 40 linked indexes were Git v2, occupied 29,327,360 allocated bytes and indexed the same 6,001 files. Each route verified 240,040 clone ID matches. Removing the first native checkout before the 40 warm requests reduced total allocation by 31.20 MB for T3 and 25.08 MB for Anton compared with their cold-start runs. Remaining filesystem and profile costs are included.

This APFS run reused the exact downloaded T3 .5399 and Anton RC3 arm64 binaries, MacBook and 6,001-file source fixture from the cold-start study. It used a fresh 8 GiB image per cache route. The stock denominator is the separately run 40-tree cache-off arm. [Cold-start comparison and exact inputs](../README.md)

Each cache route made one disposable cold create at the same commit, waited for its native cache, and confirmed the priming tree shared no clone IDs with the payload. It removed the clean priming checkout through T3 with force disabled, deleted its private branch with Git, and verified only the source was registered. The first measured warm create started after remount with the same persistent profile and existing cache. Both cache arms then retained 40 warm worktrees on distinct branches. The source, Git objects, all profile and cache files, priming metadata and the 40 linked indexes count in the final occupancy.

The runner measures the priming lifecycle from starting a private T3 process through its shutdown after removing the priming tree and branch. Elapsed time includes cache checks. CPU comes from reaped child user plus system time. The raw records also report the cold RPC, wait from response to cache observation, and removal separately. [Raw samples](raw.json)

After final capacity accounting, Git detected an in-place edit in one warm checkout. The source, cached file and a second checkout kept their bytes. Restoring the test file returned the tree to clean status.

The initial built-in run used a text wrapper that removed the leading space from Git’s porcelain output. Its repeat used raw NUL-delimited bytes and passed the edit test. After a server restart, the completed built-in checkpoint was retained and the Anton arm was repeated on a fresh volume. Each reported arm has all 40 observations and its own passing edit check. Timing comparisons span separate sessions on one machine.

## Reproduce

Apply the delta to the cold-start runner in a disposable copy of the repository, then run the same command with a fresh output path. [Runner delta](capacity.patch)

```sh
git apply bench/results/checkout-macos-rc3/forty/prepared/capacity.patch
```
