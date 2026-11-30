# Hash the bytes that Git will read

The Rust writer can clone each payload range into a private pack first, then verify the resulting bytes from that inode. It streams the Git object hash, Adler-32 and pack checksum from the staged data. This removes the earlier private input snapshot and leaves the pack pages available to Git's following index operation. Publication requires a matching expected object ID. A real concurrent source edit triggered a clean rejection in the native test. [Physical mapping, boundary and race checks](../checks/pack-readback/README.md)

## Full public source

Two reversed sequences each used three fresh zstd Btrfs volumes, the same 6,001-path T3 source and four linked worktrees. The 230 selected objects and both direct writers' logical pack contents were identical. The retained totals include the source, Git objects and indexes, worktrees, and filesystem metadata. All checks for exact object IDs, file modes, Git integrity and independent edits passed. MB uses decimal units. [First order](full/readback-forward.json) · [Reversed order](full/readback-reverse.json)

| Route | Retained MB, trials 1 / 2 | Device reads, MB | Device writes, MB |
| --- | ---: | ---: | ---: |
| Ordinary worktree sharing | 135.14 / 135.40 | 0 / 0 | 388.67 / 388.67 |
| Direct pack, private source snapshot | 120.46 / 120.82 | 69.87 / 69.87 | 373.94 / 375.02 |
| Direct pack, verify from staged pack | 120.65 / 120.55 | 46.00 / 46.00 | 374.39 / 374.40 |

Verifying the staged pack saved 23,875,584 read bytes, or **34.2%** of the direct writer's setup reads. Combined reads and writes across the measured lifecycle were still **8.2% higher** than ordinary sharing. Pack generation time changed direction between the two orders. Trials ran on a shared host, and filesystem and device counts are stronger evidence here than small timing differences.

A separate layout test wrote the payload ranges first and filled the gaps in a second pass. This cut cold worktree reads from 100 to 16 operations against the earlier buffered pack, but increased cold Git reads from 8 to 237. The whole volume also grew. [Staged layout controls and complete counters](striped/README.md)

## Eight large files in packaged T3

In another six-guest series the staged-pack writer reduced setup reads from 5,423,104 to 4,157,440 bytes. Opening the eight ordinary worktree files after eviction used 8 device reads and 1.27 MB. Reading their blobs through native Git after eviction used 234 reads and 4.23 MB. The corresponding ordinary-pack control recorded 5 reads and 0.97 MB. Warm device reads were zero on both paths. [Guest samples, byte checks and timings](readback.json)

Packaged Linux T3 .5452 created twelve worktrees in each of six private profiles. All 72 checkouts and 96 browser transcript opens passed. In the two reversed blocks, checkout plus first status across twelve requests took **1.99 / 2.06 s** with staged pack verification, **1.93 / 1.95 s** with ordinary sharing, and **2.12 / 1.86 s** with stock Git. Median warm thread navigation was **83.5 / 85.9 ms**, **75.1 / 84.7 ms** and **76.3 / 76.2 ms** respectively. The staged-pack layout did not consistently improve checkout or navigation. [Raw T3 profiles](t3/readback.json) · [Prior direct layout and read-cost chart](direction.md)

To reproduce, pass `--direction readback --object-reads` to the eight-file runner. Use `--compare-readback` with the [complete source](full/run.py) or [T3](t3/run.py) runner. Repeat the full-source run with `--reverse`.
