# Repacking the public Git catalog

Native Git reduced the object directory of the pinned T3 catalog by **29.59 MB (18.8%)** when it recomputed deltas. Two independent runs produced the same byte counts. Each took about two minutes of CPU. The catalog is a fixed cost shared by all 13 worktrees in the [whole-volume test](../../../../btrfs-snapshot-metadata/public/README.md).

| Method | Object directory | Pack files | Repack CPU |
| --- | ---: | ---: | ---: |
| Original nine packs | 157.40 MB | 140.61 MB | n/a |
| Reuse existing deltas | 150.05 MB | 134.22 MB | 11.39 s |
| Recompute deltas, window 50 | 127.80 MB | 111.97 MB | 117.28 and 121.67 s |

The table sums regular-file lengths under `objects/` in decimal MB. Every run worked on a separate copy of the public partial clone with network fetch disabled. Git reported the same 407,105 locally present objects, types, lengths and refs before and after. Git verified every resulting pack. The new single pack remained a promisor pack. These experiments used Git 2.56.0 and one packing thread. [Standard repack](repack.json) · [First run with new deltas](redelta.json)

In two reversed checkout pairs, stock took 2.57 and 1.14 seconds to create a checkout and run its first clean status. Repacked Git took 1.30 and 2.84 seconds. All four worktrees matched the pinned 6,022-file manifest. The faster route changed with order. The raw record includes process CPU and kernel-reported block I/O on a shared host with an active page cache. This probe ran only on disposable copies. [Checkout observations](redelta-checkouts.json)

Run the [probe](probe.py) on a disposable Btrfs scratch directory with an existing copy of the public catalog.

```sh
python3 bench/btrfs-ranges/volume/queues/catalog/probe.py \
  --source "$PUBLIC_BARE_CATALOG" --scratch "$SCRATCH" \
  --redelta --checkout-pairs 2 --output "$OUTPUT"
```
