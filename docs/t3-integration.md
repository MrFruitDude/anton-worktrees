# T3 integration

The published Rust release candidate works with the packaged T3 server without a client change. The app continues to own its worktree paths, branch setup, progress reporting, locks and removal. Ordinary filesystem reads open the files directly.

**Anton remains an optional system installation.** On T3 nightly `.5413`, repeat creation on a Mac mini took 388 ms with T3's built-in cache, 1,368 ms with stock T3 and 1,974 ms with the downloaded Anton RC4. Both caches shared all 6,001 tracked files on all six repeat hits. On Linux, this T3 build used ordinary Git and the RC4 worker subsequently shared duplicate bytes. [Packaged Mac comparison](../bench/results/checkout-macos-rc4-5413/README.md) · [Linux checkout and browser trials](../bench/results/t3-linux-5413/README.md)

Across 40 cold-on-demand Mac checkouts with the runtime home outside the volume, stock used 5,433 MB, the built-in cache used 550.26 MB and RC3 used 550.82 MB. A separate Apple-tool trial had 40 prepared hits per cache route. An experimental source-sharing seed used 288.82 MB versus 404.91 MB with T3. Preparing the source-sharing seed took 3.43 CPU seconds versus 0.90 with RC4. [Cold starts](../bench/results/checkout-macos-rc3/forty/isolated-home/README.md) · [Prepared caches and qualifiers](../bench/results/apfs-source-rc4/README.md)

For ten prepared checkouts on a MacBook, with provider caches on a separate volume, the T3 cache added 31.42 MB and Anton RC3 added 31.80 MB. Earlier whole-volume trials include disposable provider state, which grew by about 100 MB in one measured run. [Allocation attribution](../bench/results/checkout-macos-rc3/metadata/README.md)

A separate Mac experiment changes how T3 prepares files inside its private cache staging directory. T3 still publishes the cache, creates worktrees and owns Git registration. On 1,615 TypeScript files, four worktrees plus source and cache used 100.8 MB with direct compressed extraction and 124.7 MB with T3. Cache preparation used 0.94 versus 0.39 CPU seconds. Full reads after remount sped up, while warm reads and small partial reads slowed down. The trial accepts two pinned trees. General Git checkout transformations, symlink timestamps and the measured costs still limit upstream use. [Before and after chart](../bench/apfs-compression/current/README.md) · [Ordinary file reads](../bench/apfs-compression/current/reads.md)

| Host | Integration tested | Result |
| --- | --- | --- |
| Linux Btrfs | Register the source repository with Anton. T3 invokes its usual Git. The user service compares eligible tracked ranges after creation and shares equal bytes. | All 32 Linux checkouts in the paired holdout were clean. Thirteen additional browser clicks overlapped verified dedup operations. Median click latency at those positions was 77.5 ms stock and 78.3 ms during maintenance. |
| macOS APFS | Register and warm the repository. Start T3 with the installed Git adapter on its PATH. Each eligible new checkout gets independent writable files backed by shared blocks. | All 16 managed creates hit the cache, including the first create under each missing project directory. Median creation rose from 194.7 to 262.8 ms. |

The holdout used disposable profiles, four real Git worktrees per profile and synthetic transcripts in packaged T3 nightly `0.1.14-nightly.20261127.5345`. [Holdout and chart](../bench/results/thread-open-holdout.md) · [Concurrent maintenance](../bench/results/thread-open-overlap-btrfs.md) · [Install and PATH](native-install.md)

## Upstream decision

T3 already has an optional checkout cache that clones a private checkout on APFS. Its worktree driver selects that path only when fast checkout is enabled and the checkout is eligible. An upstream proposal needs to demonstrate an advantage over that path as well as stock Git. [T3 checkout cache](https://github.com/pingdotgg/t3code/blob/c48413adf9ccba9aace252012155bdc8e99b9e5a/apps/server/src/vcs/worktreeCheckoutCache.ts#L96) · [T3 worktree driver](https://github.com/pingdotgg/t3code/blob/c48413adf9ccba9aace252012155bdc8e99b9e5a/apps/server/src/vcs/GitVcsDriverCore.ts#L6698)

On T3's own server source, median warm creation took 413 ms with stock Git, 481 ms with T3's native cache, and 979 ms with Anton RC1. After eight worktrees across three commits, the source, worktrees and checkout caches held 380, 127 and 297 MiB of distinct regular-file data respectively. All nine Mac blocks across both corpora favored T3's cache over Anton RC1 for creation. Warm thread opens were within about 1 ms across the three arms. [Native cache comparison, chart and raw trials](../bench/results/t3-builtin-cache.md)

In six counterbalanced blocks on a larger 6,001-file T3 source checkout, RC2 took 1,756 ms per warm request, native T3 224 ms, and stock Git 1,016 ms. All 18 expected hits per cached arm were verified. The same RC2 build took 299 ms to create the checkout from the CLI versus 439 ms with Git. The app runs an index refresh inside the request. [CLI and packaged RPC measurements](../bench/results/checkout-macos-rc2.md)

Mac creation latency and total device traffic exceed stock Git in the measured fixtures. Anton remains an optional system installation. Existing threads and worktrees continue to open through T3's normal code paths. [RC disk measurements](../bench/results/device-io-rc.md)

Two Mac experiments also tested letting Git fill stat entries on the final inodes. The bulk version took 1,559 ms on warm packaged requests against 191 ms with T3's cache. On Linux the buffered background worker reduced writes and read operations against the earlier worker on isolated devices, with a small sample of confirmed overlap during thread opening. The upstream integration remains unqualified. [Mac qualification](../bench/apfs-native-index/README.md) · [Linux qualification](../bench/btrfs-ranges/buffered/README.md)

A Rust staging prototype also copied already-compressed bytes from T3's own Git pack into 1,385 of 1,615 tracked TypeScript files. Stock Git materialized the other paths. Across matched .5399 profiles this saved 8.4% of total allocation and 32.1% of virtual-device read bytes. Cache preparation used more CPU and warm checkout rose from 161 to 183 ms. The results support keeping the installed T3 default. [Rust staging chart and qualification](../bench/apfs-compression/pack/t3/README.md)
