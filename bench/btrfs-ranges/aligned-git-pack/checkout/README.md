# Aligned-pack checkout with native Git on Btrfs

Two reversed triplets used two 16 MiB deterministic incompressible assets, a regular text file, a symlink, native Git branches and linked-worktree indexes. Each profile retained twelve distinct worktrees. The runner disabled filesystem compression for the fixture directory so mapped extents could be checked directly. Cache state was natural. [Full timings, CPU and I/O](results.json)

- **A, ordinary pack and native checkout.** Git created and indexed an ordinary asset pack, then performed twelve native `git worktree add` commands.
- **B, aligned pack and native checkout.** The aligned writer created an ordinary Git-readable pack with page-aligned raw asset spans. Native Git still decoded the pack during checkout.
- **C, aligned pack and reflink checkout.** The runner validated the pack offsets and primed the existing source from those spans. It used native `worktree add --no-checkout`, `read-tree HEAD`, and selective `checkout-index` for the non-assets. The first linked worktree assembled assets directly from pack spans using `FICLONERANGE`. The next eleven used whole-file reflinks from that verified worktree. Normal Git then refreshed its own index with `update-index -q --refresh --force-write-index`.

All profiles used native strict pack indexing, verified the same pack bytes before and after install, removed duplicate loose asset objects, ran Git fsck and checked both native blob decodes. All 72 retained checkouts verified branch, commit, staged index entries, asset hashes, text content, symlink and clean first status. A separate fresh control per profile changed one byte and restored exact mtime before first external status. Each edit was detected, and its source, twelve siblings, pack and pack index stayed unchanged.

## Results

| Block | Route | First create + status | All 12 creates + first status | All charged stages | Asset, pack and pack-index extent union |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | A | 149 ms | 1.808 s | 6.381 s | 469,774,336 B |
| 1 | B | 150 ms | 1.833 s | 6.227 s | 472,010,752 B |
| 1 | C | 128 ms | 2.580 s | 7.984 s | 35,803,136 B |
| 2 | C | 128 ms | 2.604 s | 8.814 s | 35,803,136 B |
| 2 | B | 153 ms | 4.405 s | 10.215 s | 472,010,752 B |
| 2 | A | 160 ms | 3.393 s | 7.516 s | 469,774,336 B |

The charged stages include fixture creation, pack build and install, aligned-span validation where used, native pack checks, source priming for C, twelve creates and first statuses, and writeback. Elapsed wall through storage and correctness checks also favored A over C in both blocks, 7.443 vs 9.325 s and 8.654 vs 10.160 s. That elapsed time includes per-tree validation and FIEMAP checks. The separate edit control is outside the retained workload. Writeback can include activity elsewhere on the mount.

C cut mapped asset, pack and pack-index storage by **13.12×** against A in both blocks. All raw asset spans in the source and twelve worktrees mapped exactly to the packed spans. The FIEMAP scope includes the pack and all assets in the source and worktrees. It excludes Git refs, worktree administrative files and filesystem metadata. The pack index was inline and contributed zero external mapped bytes. B tested Git's native decode cost without reflinking. Checkout and first-status totals were almost equal to A in block 1, then slower in block 2. The first checkout was faster with C in both blocks, but the full charged lifecycle was slower than A in both. Two triplets on a shared host give a workload-specific observation.

## Where the checkout work goes

Over twelve creates and statuses, C reported 384 MiB in task-accounted backing reads and about 1.2 MB in writes in each block. A reported zero backing reads in block 1 and 749,568 bytes in block 2, with about 404 MB in writes in each. C checkout and status CPU was 2.54 s in both blocks, compared with 1.77 and 2.82 s for A. A 2 MiB write, fsync and read control verified that the accounting captured backing writes and reads into userspace. These are Linux task counters for the harness and reaped children. They do not measure device-level I/O.

A separate one-worktree probe attributed all 32 MiB of fresh clone reads to native `update-index --refresh --force-write-index`. `read-tree`, selective checkout and first status reported zero backing reads. That first status still consumed 105 ms and approximately 105 ms CPU, consistent with Git checking data from the now-populated file cache. Physical block sharing reduced writes and allocation while native index validation still read the cloned data. [Per-command CPU and I/O](refresh.json)

## Reproduce

Run `run.py` with `--writer`, `--scratch` on a private Btrfs directory and `--output`. Use `refresh-probe.py` with the same arguments for the per-command observation. Both remove their scratch profiles.

[Matrix runner](run.py) · [Refresh probe](refresh-probe.py)
