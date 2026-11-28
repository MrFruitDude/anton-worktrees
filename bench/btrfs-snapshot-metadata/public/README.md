# Btrfs snapshot checkout on the public T3 source corpus

In one matched pair, the snapshot and native index-refresh experiment retained **649,035,776 bytes** above empty versus **1,955,299,328 bytes** with ordinary Git, a **3.01×** whole-volume reduction. The additional space needed after setting up the shared Git catalog and source checkout fell from **1,658,212,352 to 351,784,960 bytes**, a **4.71×** reduction that charges the seed, all worktrees and their private Git indexes. Creation and first Git status together used **43.65 s** of process CPU, versus **15.15 s** for stock Git.

![Whole-volume storage and checkout CPU on public T3 source](comparison.png)

Two reversed pairs on an equally compressed Btrfs volume retained 890 MB with ordinary Git and 316 MB with source-shared snapshots. [Matched zstd results and device I/O](zstd/README.md)

## Retained capacity and checkout cost

| Measured quantity, one trial per arm | Stock Git | Snapshot + native index refresh |
| --- | ---: | ---: |
| Shared Git catalog, bytes above empty | 158,416,896 | 158,416,896 |
| Source checkout increment, bytes above catalog | 138,670,080 | 138,833,920 |
| Seed increment, bytes above catalog and source | 0 | 138,326,016 |
| All data bytes above empty | 1,794,211,840 | 585,531,392 |
| All metadata bytes above empty | 161,087,488 | 63,504,384 |
| All system bytes above empty | 0 | 0 |
| Total retained bytes above empty | 1,955,299,328 | 649,035,776 |
| Total increment above catalog and source | 1,658,212,352 | 351,784,960 |
| Catalog setup with flush, elapsed | 7.59 s | 11.19 s |
| Source setup with flush, elapsed | 6.04 s | 10.97 s |
| Extra seed setup with flush, elapsed | 0 | 42.31 s |
| Twelve creates, elapsed | 58.61 s | 270.77 s |
| Twelve first statuses, elapsed | 5.87 s | 4.13 s |
| Twelve creates plus first statuses, elapsed | 64.48 s | 274.90 s |
| Twelve creates plus first statuses, process CPU | 15.15 s | 43.65 s |
| Final guest flush, elapsed | 0.08 s | 0.35 s |

The separate native seed itself added 125,939,712 data bytes and 12,386,304 metadata bytes before the targets. Unchanged physical extent maps matched the registered seed in 36 of 36 observations across three files and twelve targets. The same three public files matched the source in zero of 36 stock observations. The known source and catalog already occupied 297,086,976 bytes in stock. With that footprint fixed, even zero bytes for new linked worktrees would cap stock-relative whole-volume reduction at 6.58×. [Raw matched trial data](results.json)

Both guests verified all 13 pinned manifests and all 78,259 materialized regular-file contents. Native Git 2.56.0 detected an immediate same-size edit with restored nanosecond mtime using default settings. The other checkouts, source and seed kept their bytes. The later per-call `core.trustctime=false` and `core.checkStat=minimal` probes each missed their immediate edit in both arms. Default Git detected them afterward. Git restored clean status and removed the selected linked worktree in both trials.

The initial stock-then-snapshot pair completed on a shared host. Full file readback outside the timed checkout phases took 307.13 s for stock and 193.08 s for snapshot. The reverse pair was deferred to test seed sharing. Treat elapsed timings as observations from these two guests.

## Scope and method

This is a native Git experiment in disposable KVM guests. The fixture is the same [public sparse T3 source corpus](../../results/t3-source-corpus.md) as the [earlier full-volume worker experiment](../../btrfs-ranges/volume/README.md). It uses a main checkout and 12 linked worktrees across the pinned first-parent commit sample. One linked worktree repeats the main commit. All 13 use the same cone covering `packages`, `apps/web/src`, `apps/server/src` and `apps/desktop/src`. The [synthetic snapshot qualification](../README.md) separately varied sparse paths.

One offline public Git catalog was copied onto each fresh 4 GiB guest Btrfs device. The working repository used it via Git alternates. The snapshot route charged its extra registered seed and all native Git administrative files. Each target used a Btrfs snapshot of that seed, its own Git pointer, a fresh index built by native Git, restored sparse flags, native stat refresh and a native revision switch. Stock used native registration, sparse setup, and detached checkout. Each target ran its first ordinary Git status immediately after creation. Each guest verified all 13 manifests against the earlier corpus, including 78,259 regular files, and checked clean Git status. The runner checkpointed completed guests independently.

Volume allocation sums Btrfs data, metadata and system bytes used after synchronous unmount and remount, less the same guest's empty baseline. It includes the shared public catalog, checkout files, seed where applicable, Git indexes and other filesystem metadata. The boot image and tools are on a separate device. File extent checks sample three named unchanged public files.

Each two-vCPU KVM guest used plain Btrfs with data SINGLE and metadata DUP. Catalog, source and seed setup times include flush. Target creation and first status times are command elapsed and process CPU. Final flush and verification are recorded separately. Stock sparse setup uses the existing corpus helper's nice and idle I/O priorities. The timings compare complete native Git procedures on this host.

## Reproduce

Use Linux x86-64, KVM, QEMU, a readable bootable kernel, Python 3.11 or later, Git, btrfs-progs, ext4 tools, nice and ionice. Provide a bare public T3 catalog with the pinned revision and all selected blobs present. The guest has no network and disables lazy fetch. The recorded catalog digest identifies the exact object layout. A rebuilt public catalog can differ in pack layout while preserving the expected Git manifests.

From the repository root:

```sh
python3 -B bench/btrfs-snapshot-metadata/public/run.py \
  --catalog "$PUBLIC_BARE_CATALOG" --qemu "$QEMU" --kernel "$KERNEL" \
  --bios-dir "$QEMU_BIOS" --pairs 2 --output "$OUTPUT"
```

The runner records its inputs by SHA-256 and supports `--resume` with the same verified trial prefix. The catalog and source files are fixture inputs and are excluded from this report. [Host runner](run.py) · [Guest experiment](guest.py)

## Supplemental source-to-seed sharing

A third, fresh guest used the exact catalog, kernel and base guest sources from the matched pair. After independently writing the source and the same-commit seed through Git, it sent same-path, same-size regular files to Linux `FIDEDUPERANGE` before any snapshot. The kernel accepted 114,505,954 logical bytes over all 6,022 eligible files. The accepted byte count describes the comparisons. The capacity rows record the storage savings.

| Measured quantity | Unshared seed | Shared seed, one supplemental guest |
| --- | ---: | ---: |
| Seed data bytes above source and catalog | 125,939,712 | 4,595,712 |
| Seed metadata bytes above source and catalog | 12,386,304 | 11,763,712 |
| Total seed bytes above source and catalog | 138,326,016 | 16,359,424 |
| Total retained bytes above empty | 649,035,776 | 527,364,096 |
| Total increment above source and catalog | 351,784,960 | 230,309,888 |

The direct sharing step plus its flush took 34.42 s elapsed and 3.95 s process CPU. The full seed setup with sharing took 36.48 s elapsed and 4.91 s process CPU. The twelve creates and first statuses in this supplemental guest took 98.88 s elapsed and 23.07 s process CPU. The single later sample measures capacity and correctness. Host timing varied across the three guests.

The resulting whole volume used 121,671,680 fewer bytes than the unshared snapshot baseline. Relative to original stock, whole-volume and incremental reductions were 3.71× and 7.20×. Three sampled source extent maps matched the seed and all twelve target samples. The guest reverified the full seed and all 13 corpus manifests. Dirty edit, peer isolation, override parity and native removal checks passed again. [Supplemental measurements](shared-results.json)

Use the same kernel and catalog inputs and the completed baseline checkpoint:

```sh
python3 -B bench/btrfs-snapshot-metadata/public/run_shared.py \
  --baseline "$OUTPUT/results.json" \
  --catalog "$PUBLIC_BARE_CATALOG" --qemu "$QEMU" --kernel "$KERNEL" \
  --bios-dir "$QEMU_BIOS" --output "$SHARED_OUTPUT"
```

[Supplemental host runner](run_shared.py) · [Seed sharing guest](shared_seed.py)
