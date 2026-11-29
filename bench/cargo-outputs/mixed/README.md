# Existing Rust build outputs across twelve Anton worktrees

The released alpha.5 worker reduced retained storage from **890–892 MB to 353 MB** on a replay of this repository's mixed Rust build outputs. That is about **60% less, or 2.52×**, across two reversed pairs on fresh Btrfs filesystems with zstd level 3. Earlier tests reached 11× with the same four large dependencies in every worktree. The actual worktrees contained many unique outputs. [Duplicate-heavy comparison](../large/README.md)

![Stock Git and Anton retained allocation in both reversed Btrfs pairs](retained.png)

| After setup, including the final remount | Native Git | Native Git with alpha.5 |
|---|---:|---:|
| Retained space, pair 1 | 891.90 MB | 353.44 MB |
| Retained space, reversed pair | 890.14 MB | 353.40 MB |
| Cold maintenance device reads, excluding the remount | 0.016 MB | 648.97–649.16 MB |
| Cold maintenance device writes, excluding the remount | 0 | 82.44–82.87 MB |

The census found 12 worktrees with eligible Rust artifacts among 36 registered worktrees. All 1,480 eligible files were included, preserving actual names, contents and which files occurred in each tree. They held 2.66 GB of logical data, with 415 distinct contents and 154 repeated groups. The corpus contained 613 libraries and 867 metadata files, including 30 groups with matching paths and lengths but differing contents. It excluded sizes outside worker policy and files that failed its regular-file, ownership or link-count checks. This measures ignored Cargo outputs and a minimal Git scaffold. Additional files in the live worktrees were outside the measured volumes. [Observed inventory, with private roots removed](observed-inventory.json)

Each guest started with disjoint file extents and private inodes. The guest remounted the data disk and cleared its own page cache before maintenance. The worker accepted 1.548 GB across 126 bounded passes in each trial. It consumed 2.37 seconds of guest process CPU in the reversed trial. The trials drove the passes consecutively, taking 17–30 seconds. Every file matched its independent input SHA-256 and kept its inode. Editing one copy in each of the 154 repeated groups left its peer intact. All verification and test edits followed the retained-space measurement. Reads and writes refer to the guest data device. [Stock first](result.json) · [Anton first](reverse-result.json)

A further native experiment looked for equal aligned ranges inside differently named files. After alpha.5 it read another 1.76 GB to save 2.02 MB, or 0.57%. [Cross-file comparison](crossfile/README.md)

A separate [seekable archive experiment](chunks/README.md) measured block sharing across shifted file offsets, full lossless reconstruction and warm random read latency.

## Reproduction

Run `python3 inventory.py --repo "$REPO" --output "$SCRATCH/inventory.json"` on your own public Anton worktree family on Linux. This generates the paths required for a local replay. The published inventory omits host paths. Prepare the compiler guest boot image with the [device harness](../build-once/device/fair_trial.py), download the static [alpha.5 Linux package](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5), and pass the disposable inputs to the runner. Both original runners require a 12-worktree inventory. A different corpus will yield different measurements.

```sh
python3 run.py --inventory "$SCRATCH/inventory.json" --boot "$BOOT_IMAGE" \
  --worker "$ANTON_BINARY" --qemu "$QEMU" --bios-dir "$BIOS" --kernel "$KERNEL" \
  --scratch "$SCRATCH" --output "$SCRATCH/stock-first.json"
```

Run [reverse.py](reverse.py) with the same flags and a new output file for the opposite order. Both scripts require a KVM-capable Linux host, a large scratch directory and the Btrfs and ext4 utilities. The original raw records retain the digests of the measured sources and the private input manifest. The public launchers resolve their imports relative to this repository and accept an explicit scratch path.
