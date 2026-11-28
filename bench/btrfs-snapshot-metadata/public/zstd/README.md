# Compressed Btrfs worktrees on public T3 source

Across two reversed pairs, snapshots sharing a seed with the source used **2.81 to 2.82× less total space** than ordinary Git on the same compressed filesystem. Space added after setting up the shared catalog and main checkout fell **6.61 to 6.65×**. Both used Btrfs `compress=zstd:3` from the first write. These results come from a native Git research prototype on 12 linked worktrees spanning 12 revisions.

| Trial in execution order | Whole MB | Added after source MB | Device read MB | Device write MB | Create and first status CPU s | Seed CPU s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A stock | 889.84 | 676.15 | 86.83 | 682.82 | 13.88 | 0.00 |
| A snapshot | 315.64 | 101.61 | 740.13 | 228.41 | 19.11 | 3.17 |
| B snapshot | 316.19 | 102.27 | 740.00 | 229.70 | 25.00 | 3.29 |
| B stock | 889.94 | 676.34 | 86.83 | 685.36 | 13.95 | 0.00 |

MB is decimal. Whole allocation counts used data, metadata and system bytes above the same volume when empty, after unmount and remount. Added space includes all linked worktrees and indexes, plus the snapshot seed. The stock catalog and source occupied approximately 214 MB before linked checkouts. With those fixed, even free linked checkouts could reduce the 890 MB stock total by only **4.17×** on this fixture.

Device counters include seed preparation when applicable, all 12 creates, their first statuses and final flush. Catalog and source preparation, intermediate remounts and verification reads are outside these counters. Each guest used a private virtual block device. CPU measures the checkout processes and their children on a shared host. Compression reduced retained bytes and the snapshot procedure reduced writes further, while increasing reads and CPU compared with equally compressed stock Git.

All four guests matched the same 13 pinned path, mode and content manifests covering 78,259 files per guest. Native Git detected the same-size edit with restored mtime on default settings, and preserved peer bytes. Both routes missed that edit with the two tested reduced-stat overrides. All 36 sampled snapshot file maps matched the source in each snapshot run. FIEMAP confirmed encoded extents in every sampled path group. [Plain-volume comparison and fixture](../README.md)

## Reproduce

Use the pinned catalog and kernel described in the parent report and run once per arm on a fresh directory, in the order shown. The runner checks input digests, manifests and native Git outcomes against the earlier uncompressed experiment. [Host runner](../run_zstd.py) · [Guest](../zstd_guest.py)

```sh
python3 -B bench/btrfs-snapshot-metadata/public/run_zstd.py \
  --baseline bench/btrfs-snapshot-metadata/public/results.json \
  --catalog "$CATALOG" --kernel "$KERNEL" --qemu "$QEMU" --bios-dir "$BIOS" \
  --arm stock --output "$NEW_RESULTS_DIR"
```

Raw observations in execution order. [Stock A](a-stock.json) · [Snapshot A](a-snapshot.json) · [Snapshot B](b-snapshot.json) · [Stock B](b-stock.json)
