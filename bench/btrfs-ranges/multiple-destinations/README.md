# Sharing one Btrfs range with several worktrees

One Linux `FIDEDUPERANGE` call can compare a source range with several independent destinations. On eight linked worktrees, groups of eight cut calls from **256 to 32** and median process CPU from **11.45 to 9.66 ms**. Median wall time rose from 15.71 to 17.58 ms. All widths retained exactly the same physical file data.

| Destinations per call | Calls | Median wall (ms) | Median CPU (ms) | Distinct file data, before → after (MiB) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 256 | 15.71 | 11.45 | 36.00 → 4.125 |
| 4 | 64 | 19.55 | 10.07 | 36.00 → 4.125 |
| 8 | 32 | 17.58 | 9.66 | 36.00 → 4.125 |

Six blocks ran all six width orders. Each of the 18 trials began with an independent source and eight fresh Git worktrees containing 32 files of 128 KiB. One destination had a same-size edit before sharing. The kernel accepted the other 255 ranges (31.875 MiB) and reported the differing range separately every time. FIEMAP measured the union of file extents before and after. Full file bytes, native Git status and a second independent edit passed across all 144 worktrees.

Wall time includes starting the Rust process, opening descriptors and waiting for the kernel. Paired CPU favored eight destinations in five of six blocks. Wall time varied from 8.9 to 77.0 ms across arms. Both child block-I/O counters read zero on this warm fixture. No physical-device traffic conclusion is possible. The released worker also selects jobs in SQLite and skips ranges already shared. This isolated experiment does not qualify changing its queue or the T3 integration. [Raw trials](results.json) · [Rust probe](probe.rs)

Use a disposable folder on native Btrfs, with at least 50 MiB free on the volume. From the public repository root:

```sh
study=bench/btrfs-ranges/multiple-destinations
rustc --edition 2021 -O "$study/probe.rs" -o "$SCRATCH/probe"
PYTHONPATH=bench python3 "$study/bench.py" --binary "$SCRATCH/probe" \
  --scratch "$SCRATCH" --output "$SCRATCH/results.json"
```

[Trial harness](bench.py)
