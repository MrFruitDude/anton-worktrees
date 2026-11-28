# Forty cold-on-demand APFS checkouts with HOME outside the image

Anton RC3 used **550.82 MB** versus stock's **5,433.43 MB**. That is **9.86×** smaller including source and setup, and **13.64×** smaller for growth after setup. The 10× total-size ceiling was **543.34 MB**. Anton was **7.47 MB** above it and **0.55 MB** above T3's built-in cache. [Exact bytes and ratios](summary.json)

| Route | Source and profile above empty | Growth after setup | Total above empty | Stock ÷ total | Stock ÷ growth | Confirmed cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock T3 | 164.61 MB | 5,268.82 MB | 5,433.43 MB | 1.00× | 1.00× | 0 |
| T3 built-in | 164.71 MB | 385.55 MB | 550.26 MB | 9.87× | 13.67× | 39 |
| Anton RC3 | 164.61 MB | 386.21 MB | 550.82 MB | 9.86× | 13.64× | 39 |

MB is decimal. Total subtracts the settled empty image. Growth subtracts the settled source and profile before the first cache miss. Both cached routes include cache creation. The 40 Git indexes allocated **29,327,360 B** in every route.

| Route | First create RPC | Median repeat create RPC | Median repeat first Git status | Excluded HOME growth |
| --- | ---: | ---: | ---: | ---: |
| Stock T3 | 2,870 ms | 2,492 ms | 86 ms | 105.78 MB |
| T3 built-in | 1,808 ms | 1,193 ms | 28 ms | 105.72 MB |
| Anton RC3 | 2,487 ms | 1,956 ms | 25 ms | 105.77 MB |

The separate runtime HOME accumulated about 106 MB of allocated files in each measured phase, mainly under `.codex` with a smaller npm cache. The [earlier contained-HOME runs](../../metadata/README.md) found this growth could differ by route and run order. [Raw measurements](raw.json)

## Method

The test used fresh 8 GiB ownership-enabled APFS images for each route, one Apple Silicon MacBook on macOS 27.2.1, packaged T3 `v0.1.14-nightly.20261128.5399`, packaged Anton `v0.2.0-rc.3`, and Git 2.55.0. Each route created 40 native T3 RPC worktrees at the same pinned commit with distinct branches. Stock ran with T3's cache off. Built-in enabled T3's cache. Anton set T3's cache off and used the Anton Git shim. Both cached routes started empty and populated a cache on demand from the first checkout. [Pinned release inputs and fixture](../../README.md)

The runner used `sync`, detach and reattach before each empty, baseline and final container measurement. It kept the source, Git catalog, linked indexes, profile database, checkout cache and XDG paths on the image. Runtime HOME sat in disposable host scratch on a separate volume. It recorded HOME's regular-file allocation before and after the measured creates, grouping Codex and npm activity. The capacity figures exclude that HOME and host-side benchmark logs.

Each of the 120 worktrees passed byte, permission, HEAD, branch, Git index and clean-status checks across all 6,001 tracked regular files. Before each result was accepted, the runner checked each tracked file's APFS clone ID, file-allocation size, private-stream size and clone refcount. Stock and first cache-miss checkouts had private payload allocation. Each warm cache hit matched all 6,001 payload clone IDs and reported zero private payload bytes. After final allocation, a one-byte in-place edit in each route was detected by Git. The source, peer worktree and applicable cache retained the original bytes. Restore returned the edited worktree to clean status.

Both cached routes have one cold sample and 39 repeat samples. Timings describe these runs on a MacBook also hosting an independent experiment. The outcome applies to unchanged worktrees at this one commit.

The first built-in attempt stopped before any request passed verification. The harness carried a device number across remount, and macOS reassigned it. The corrected harness checks the current mount after each settlement. The built-in route restarted on a fresh image, retaining the completed stock row. The final raw record includes this retry.

## Reproduce

Apply [the runner patch](capacity.patch) to the [original forty-tree runner](../capacity.py) in a disposable copy. Use the original runner flags and packages with fresh scratch and output paths, plus `--fixture-bundle` for archive verification. [Original invocation](../README.md#reproduce)
