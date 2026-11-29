# Avoid repeat comparisons for large Bun outputs

Native Linux Btrfs qualification for the existing opt-in large Bun worker. Base `43c076f8bf1844b6910ace92d296c232da91c0a3`. The ordinary and Zstd tests used pairs of independently written 66,123,120-byte files in disposable linked Git worktrees. Both formats ran two opposing arm orders on kernel 7.2.15 with Rust 1.99.1.

## Unchanged second sweep

Both implementations needed four bounded maintenance passes. The base submitted the full 66,123,120 bytes in 16 kernel comparisons. The candidate skipped all 66,123,120 bytes in all four trials, with zero submissions, kernel acceptances, and comparison ioctls. The ordinary trials used mapped shared bytes. The Zstd trials used the verified range memo.

| File format | Pair | Base CPU / elapsed (ms) | Candidate CPU / elapsed (ms) |
| --- | ---: | ---: | ---: |
| Ordinary | 1 | 40.00 / 104.22 | 22.50 / 192.37 |
| Ordinary | 2 | 31.13 / 201.00 | 23.18 / 833.64 |
| Zstd | 1 | 35.12 / 115.80 | 24.72 / 94.00 |
| Zstd | 2 | 34.89 / 122.45 | 24.71 / 50.42 |

The median worker CPU fell from 35.56 to 22.84 ms for ordinary extents and from 35.00 to 24.71 ms for Zstd. Ordinary elapsed time rose in both timed pairs. Zstd elapsed time fell in both. Host elapsed time also varied materially in the prepared pilot, so the experiment supports a CPU and comparison-byte reduction, with mixed elapsed results. Fixture verification read the files before each sweep, so these are warm-data timings. Cold Zstd CPU rose from 33.15–33.52 ms to 38.39–38.92 ms, including the post-comparison check and memo recording.

## Fallback controls

The figures below are per candidate sweep. Kernel-accepted bytes are the bytes reported accepted by the kernel on submitted ranges. Acceptance can include ranges that were already shared. The skipped counters account for avoided comparisons and establish neither new storage savings nor device read counts.

| Control | Submitted bytes | Kernel-accepted bytes | Skipped bytes | Comparisons |
| --- | ---: | ---: | ---: | ---: |
| Ordinary, tail edited with restored mtime | 3,208,560 | 0 | 62,914,560 | 1 |
| Zstd, tail edited with restored mtime | 66,123,120 | 62,914,560 | 0 | 16 |
| Ordinary or Zstd, replaced with independent equal inode | 66,123,120 | 66,123,120 | 0 | 16 |
| Ordinary, defragmented | 62,914,560 | 62,914,560 | 3,208,560 | 15 |
| Zstd, defragmented | 66,123,120 | 66,123,120 | 0 | 16 |
| Zstd, alternate decoded slice at the same reported address | 8,454,144 | 8,388,608 | 0 | 3 |

Each edited tail produced one kernel-reported different range. Defragmentation altered the maps while preserving ctime in all eight trial arms. The short Zstd control switched the final 64 KiB to a different decoded slice of the same backing extent. It preserved the file size, inode, mtime and entire FIEMAP response for that slice. The ctime changed, so kernel comparison still detected the difference. Every sweep preserved independent SHA-256 file hashes, modes, owner, link count, size, timestamps and deliberately dirty Git state.

## How a range qualifies

The worker asks FIEMAP for the current window and accepts only dense coverage within a fixed 256-extent buffer. Ordinary extents need the shared flag and matching physical ranges at the same logical offsets. Encoded extents also need a memo entry tied to the boot, roots, file identity, window bounds and exact observed post-acceptance shared geometry. The worker records it only after the kernel accepts the whole range and the file identities are rechecked. A recognized repeat refreshes the bounded memo's expiry after rechecking the same current state. Unsupported or changed mappings go through the existing kernel path. An encoded address alone cannot identify a decoded slice.

FIEMAP skips are advisory. Buffered or concurrent writes can move beyond the snapshot and a skip can omit an opportunity to compare. Skips issue no data modification and never contribute to the kernel-accepted counter. The existing byte, pass, donor and memo bounds still apply. A bounded amount of requested data does not impose a hard wall-time bound on FIEMAP. Git, Cargo output behavior and the default feature setting are outside the change.

## Existing behavior

All 34 Rust tests passed. The [small Bun controls](small-bun-controls.json) passed, including memo expiration and its row cap. A changed or replaced in-progress large file invalidated one recorded pair in each [resume control](resume-controls.json), and both runs reached and shared the later 8 MiB file.

An [interruption control](interrupted-control.json) killed the worker just after a 4 MiB kernel comparison completed. SQLite retained its prior cursor. The restarted worker skipped exactly the already-shared 4 MiB window and logged 61,928,816 bytes accepted across all committed passes. The [interruption test](https://github.com/MrFruitDude/anton-worktrees/blob/0cf9d604ae6c8c76912ee19535a933694e8559e6/tests/bun_large_maintain.py) checks the skipped interval and the remaining submitted bytes separately.

## Downloaded package

All six Linux and macOS builds passed. The downloaded static Linux x86-64 archive passed its SHA-256 check. Its binary ran the same native controls in a fresh Btrfs fixture. Both unchanged file formats submitted zero bytes, and every restored-timestamp edit was detected, including the encoded-slice control. This additional run used one pair per format. [Package hashes and observations](downloaded-package.json) · [CI builds and downloadable artifacts](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46237842518)

## Reproduce

Build the [base](https://github.com/MrFruitDude/anton-worktrees/tree/43c076f8bf1844b6910ace92d296c232da91c0a3) and [candidate](https://github.com/MrFruitDude/anton-worktrees/tree/0cf9d604ae6c8c76912ee19535a933694e8559e6) separately with `cargo build --release --locked`. From the candidate checkout, run its [native harness](https://github.com/MrFruitDude/anton-worktrees/blob/0cf9d604ae6c8c76912ee19535a933694e8559e6/tests/bun_large_rescan.py) on private Btrfs scratch space. It advances the hourly scan schedule only inside each disposable profile.

```sh
python3 tests/bun_large_rescan.py "$BTRFS_SCRATCH" "$BASE" "$CANDIDATE" results-new.json --pairs 2
```

The [cold device trials](../device/rescan/README.md) measure actual guest I/O on the same worker.

See [raw trial data](results.json). Base executable SHA-256 `5a53127c7019104bfce3cce7e717b14314466c9eaf126942d99c6bc2aa2230b2`. Candidate executable SHA-256 `4d53802cf1962e1762a1c4659b0eb1827100dc935ec27d2b9fbfb8d8eacd22ea`.
