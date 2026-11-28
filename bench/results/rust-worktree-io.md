# Rust worktree benchmark

Four counterbalanced pairs per filesystem, four detached worktrees per trial.
Each pair used fresh matched repositories with 128 random 128 KiB files (16 MiB
per checkout). Both arms used the same native Git and checkout arguments. The
Strata arm used the release binary's registered dispatch path, explicit
registration and warmup, and one foreground maintenance pass after one second
idle. Each read checked the full payload digest. Each edit dirtied exactly two
paths while leaving the source file sizes intact.

| Filesystem | Create median, Git / Strata | Final trial allocation, Git / Strata | Added allocation per create, Git / Strata | Strata seed hits |
| --- | ---: | ---: | ---: | ---: |
| BTRFS | 35.6 / 38.7 ms | 97.12 / 49.27 MiB | 16.012 / 0.012 MiB | 16/16 |
| APFS | 44.4 / 105.5 ms | 98.37 / 50.58 MiB | 16.094 / 0.090 MiB | 16/16 |

## Phase timings

Medians across individual operations, in milliseconds. CPU sums user and
system time for the harness and its reaped children. Read and edit include
starting a Python process. Git had no registration, cache warmup, or explicit
maintenance phase.

| Phase | Btrfs wall, Git / Strata | Btrfs CPU, Git / Strata | APFS wall, Git / Strata | APFS CPU, Git / Strata |
| --- | ---: | ---: | ---: | ---: |
| prepare | 494.09 / 473.96 | 445.98 / 452.88 | 535.87 / 527.71 | 457.11 / 440.15 |
| register | n/a / 72.51 | n/a / 5.96 | n/a / 52.01 | n/a / 24.07 |
| warmup | n/a / 528.36 | n/a / 147.21 | n/a / 108.62 | n/a / 93.42 |
| create | 35.61 / 38.71 | 77.51 / 25.83 | 44.41 / 105.53 | 145.17 / 88.07 |
| status_clean | 59.13 / 668.51 | 57.45 / 72.19 | 38.36 / 74.32 | 36.52 / 38.87 |
| read | 89.31 / 117.10 | 88.71 / 95.48 | 41.26 / 38.82 | 39.41 / 37.08 |
| edit | 55.61 / 63.71 | 52.80 / 54.97 | 32.90 / 30.40 | 30.99 / 28.57 |
| status_dirty | 4.07 / 29.35 | 3.25 / 5.18 | 37.84 / 36.03 | 36.11 / 34.28 |
| idle | 1000.07 / 1000.08 | 0.11 / 0.11 | 1008.37 / 1001.33 | 0.08 / 0.08 |
| maintain | n/a / 1454.51 | n/a / 33.55 | n/a / 73.64 | n/a / 63.51 |
| Trial total, excluding idle | 1905.61 / 10111.46 | 1689.86 / 1756.43 | 1373.46 / 1996.01 | 1652.45 / 1594.61 |

## Linux process I/O

Medians of each trial's sum across measured phases. Storage counters are
kernel-attributed process I/O. Totals exclude the allocation probes.

| Counter | Git | Strata |
| --- | ---: | ---: |
| Logical read | 84.33 MiB | 84.65 MiB |
| Logical write | 97.15 MiB | 49.33 MiB |
| Storage read | 0.00 MiB | 67.23 MiB |
| Storage write | 98.03 MiB | 66.96 MiB |
| Cancelled storage write | 0.00 MiB | 0.00 MiB |

## Allocation and I/O evidence

- Btrfs counted unique unencoded, non-inline FIEMAP data extents with
  compression disabled for the fixture. This includes repository, seed, worktrees,
  and state file data, with filesystem metadata and RAID/device overhead outside
  the measurement. Every seed hit shared the full 16 MiB payload with the seed.
- APFS counted used blocks minus the empty baseline on a new private APFS disk
  image per trial. Every seed hit added less than half a payload, corroborated by
  the matched Git trials allocating roughly one full payload per create. The
  volume captures APFS allocation including metadata. Image-backed timings are
  specific to this setup.
- Linux JSON includes process-tree logical bytes (`rchar`, `wchar`) and
  kernel-attributed storage I/O bytes (`read_bytes`, `write_bytes`, cancelled
  writes). Delayed writes and measurement activity can affect attribution.
  macOS exposes child block operation counts through rusage. A Linux user
  systemd scope exposed no `io.stat`, and the Mac shared its backing SSD with
  other activity. Scoped whole-device I/O bytes are unavailable on both hosts.
  Caches were left in place, and allocation probes ran between timed phases.
  The Linux host showed substantial shared I/O pressure during the run.

## Reproduce

```sh
cargo build --release --locked
python3 bench/worktree_io.py --binary target/release/strata-worktrees \
  --parent /existing/scratch/directory --output result.json
python3 -m unittest discover -s tests -p test_worktree_io.py
```

Use a Btrfs scratch directory on Linux. On macOS the harness makes and detaches
its own APFS disk images. Raw runs record operation order, per-checkout proof,
versions, binary hashes, and the individual measurements. Both release binaries
were built from the same source snapshot.
[Btrfs JSON](rust-worktree-io-btrfs.json) · [APFS JSON](rust-worktree-io-apfs.json)
