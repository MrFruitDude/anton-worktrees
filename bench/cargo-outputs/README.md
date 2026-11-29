# Cargo dependency output sharing on Btrfs

A read-only inventory found **1,473,711,493 duplicate logical bytes out of 2,486,336,473 bytes** (59.3%) across 1,654 nonempty `.rlib` and `.rmeta` inodes. These were real `target/debug/deps` and `target/release/deps` outputs in 11 worktrees registered to this repository. The total counts one copy per inode, and the numerator removes one donor per SHA-256 content class. None of the 1,220 extra inodes had a complete FIEMAP signature identical to its class donor. This gives an upper bound in logical bytes. [Inventory and timing records](inventory.json)

| FIEMAP coverage | Files | Measured footprint | Same-content data outside one donor |
| --- | ---: | ---: | ---: |
| Plain extents | 4 | 20,430,848 distinct physical bytes | 15,323,136 physical bytes within the scoped files |
| Encoded extents present | 1,650 | 2,465,920,417 logical bytes | Physical bytes unavailable |

FIEMAP returned complete address signatures, including for encoded extents. Encoded lengths do not supply compressed physical allocation. Out-of-scope references may also retain physical blocks, so the plain subset’s extent count does not establish filesystem space reclaimed. The experimental host used Btrfs with `compress=zstd:3` and Linux 7.2.15. The inventory used read-only, no-atime opens, unsynchronized FIEMAP queries, and inode, size and timestamp checks around reads. It issued no deduplication calls on the original artifacts.

## Filename hints and screening cost

Exact Cargo basename plus size reduced raw pair slots within the candidate groups from 6,184 to 5,704 (7.8%). A hash-first screen read the same 1,524 files and 2,022,280,982 logical bytes either way and returned the same 185 duplicate content groups. Both regimes hashed one stream per eligible inode. Timings cover content screening and omit FIEMAP. The reversed-order runs kept the existing page cache.

| Block | Screen | Wall seconds | CPU seconds | Process storage reads |
| --- | --- | ---: | ---: | ---: |
| 1 | Basename and size | 17.64 | 6.36 | 730,423,296 B |
| 1 | Size | 10.77 | 4.60 | 446,464 B |
| 2 | Size | 13.29 | 5.30 | 422,895,616 B |
| 2 | Basename and size | 17.85 | 5.44 | 574,672,896 B |

The runs read identical input bytes through the file descriptors. The storage counters and elapsed times varied with caching and other host activity.

## Disposable kernel and Cargo proof

The Rust probe used `FIDEDUPERANGE` on two byte-compared copies of a real 1,409,444-byte `.rlib`. The extent maps converged and both SHA-256 hashes stayed unchanged. A one-byte divergent file returned `FILE_DEDUPE_RANGE_DIFFERS` and kept its bytes and extent map. An existing reflink returned the same accepted-byte count even though its extents were shared before the call. A hardlink alias was skipped by inode identity. Editing the deduplicated destination changed its own hardlink alias and left the donor and other reflink unchanged.

A disposable offline Rust workspace emitted native `.rlib` and `.rmeta` files. The probe deduplicated both against independent copies. Cargo then linked and tested a downstream application whose executable printed `42`. Both dependency outputs kept their inodes, checksums and shared maps after Cargo ran. The library includes generated public constants to exercise external metadata extents. [Kernel and Cargo observations](proof.json)

## Experimental adapter coverage

The adapter requires matching profile, relative path and size, single-link inodes, and files from 64 KiB through 4 MiB. The inventory found **712,077,261 logical duplicate bytes** inside those limits, across 137 groups and 896 extra inodes. That is 28.6% of the scoped logical corpus and 48.3% of the broader duplicate-byte estimate. All eligible duplicate groups had encoded extents. The size limit excluded 372 duplicate participants. Eight multiple-link files appeared in the full corpus, and none belonged to its verified duplicate classes. These counts describe eligible opportunities before bounded donor selection and kernel calls. [Adapter eligibility](eligibility.json)

Normal `maintain` with `STRATA_CARGO_OUTPUTS=1` was tested on the experimental `v0.3.0-alpha.2` build. Separate native Cargo builds in registered source and linked Git worktrees emitted identical fixtures with remapped source paths. Both debug and release shared the transitive `.rlib` and `.rmeta` pairs, with 340,086 logical bytes accepted. In the primary-library control, both one-link `.rmeta` pairs were shared (166,866 logical bytes accepted), and both two-link `.rlib` pairs kept their independent maps and existing hardlink aliases. Default-off and all eight different-byte map checks passed. Native Cargo then tested and built the consuming executable in both profiles and worktrees for both controls, preserving the verified inodes and extent maps. [CLI observations and binary hash](cli.json)

On four compressed Btrfs volumes containing a bounded sample of these real artifacts, the enabled worker saved 33.47 MB of retained space in both pairs. Writes and CPU increased during maintenance. [Physical capacity and device counters](device/README.md)

## Reproduce

Use an idle worktree family on one Btrfs device and disposable output directories on Btrfs. The inventory reads the real outputs and writes a single selected pair into the supplied empty copy directory. The proof only performs deduplication in its own disposable directory.

```sh
scratch=$(mktemp -d "$PRIVATE_BTRFS_SCRATCH/cargo-output-proof.XXXXXXXX")
mkdir "$scratch/artifacts" "$scratch/proof"
python3 -B bench/cargo-outputs/inventory.py . --sample-dir "$scratch/artifacts" > "$scratch/inventory.json"
python3 -B bench/cargo-outputs/proof.py "$scratch/artifacts" "$scratch/proof" > "$scratch/proof.json"
python3 -B bench/cargo-outputs/inventory.py . --adapter-scope > "$scratch/eligibility.json"
python3 -B bench/cargo-outputs/cli.py "$EXPERIMENTAL_BINARY" "$scratch" > "$scratch/cli.json"
```
