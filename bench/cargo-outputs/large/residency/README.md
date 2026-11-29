# Can a worker share files without forcing cold reads?

An x86-64 Linux probe checked both files' page-cache counts with `cachestat` before submitting each Btrfs comparison. On 12 MiB files plus a 21-byte tail, both reversed pairs gave the following results.

| Initial state | Bytes accepted, eager | Bytes accepted, resident-only | Process storage reads, eager | Process storage reads, resident-only |
|---|---:|---:|---:|---:|
| Both files cold | 12 MiB + 21 B | 0 | 24.01 MiB | 0 |
| First 4 MiB cached in both | 12 MiB + 21 B | 4 MiB | 16.01 MiB | 0 |
| Both files recently written and cached | 12 MiB + 21 B | 12 MiB + 21 B | 0–24 KiB | 0 |
| First window differed, all data cached | 8 MiB + 21 B | 8 MiB + 21 B | 0 | 0 |

All 20 trials kept the original contents through sharing and preserved independent writes. The cache test predicts whether a comparison will need file data. The kernel still compares bytes before sharing. Pages can be evicted between these operations, and metadata can still require I/O. Process read counters measure attributed storage reads on this host Btrfs filesystem. They exclude filesystem work attributed elsewhere. Logical bytes accepted do not measure physical capacity. The two policies ran inside the same test harness and both took cache counts so this comparison does not isolate the syscall's overhead.

In the cold case the avoided reads come from doing no sharing at all. A background policy could favor freshly built libraries, then wait for a later opportunity. It would reclaim fewer bytes from rarely accessed worktrees. This microbenchmark used x86-64 Linux 7.2.15 with 4 KiB pages. The worker benchmark in the parent directory used its ordinary comparison policy. [All windows, cache counts and counters](result.json)

```sh
python3 probe.py "$PRIVATE_BTRFS_DIR" "$NEW_RESULTS_JSON"
```

## Packaged worker experiment

The Rust worker gained an independent opt-in for large Cargo files. The usual kernel comparison verifies every submitted window. The worker can defer cold windows until a later scan. Errors querying the page cache also defer the work. Both modes ran with the same executable built from the [resident policy source](https://github.com/MrFruitDude/anton-worktrees/tree/bcaa4b213fca86016493dcf4eec36cc6c90850aa).

With four ordinary worktrees and recently written real Cargo 1.100.1 libraries, both modes retained about 21.1 MB, accepted 184,804,755 logical bytes and read zero device bytes during maintenance. With the files cold, eager sharing read 81.6 MB and retained 21.1 MB. Deferring cold windows read 0.33–0.34 MB and retained 82.1 MB. The deferred sweeps took 24 invocations versus 13 eager and wrote 9.15 MB versus 6.32–6.42 MB. These additional metadata writes warrant testing a cheaper whole-file check. [Warm trials](resident-device-warm.json) · [Cold trials](resident-device-cold.json)

## Skip a completely cold destination in one check

The next worker checks the rest of a destination once after encountering a cold window. If the file has no cached pages, it moves on to the next file and charges one file check. Its bytes count separately from window comparisons. In two reversed four-worktree pairs this cut the cold sweep from **24 passes to 3**, and maintenance writes from **9.12–9.19 MB to 2.68–2.81 MB**. Process CPU fell from 0.15–0.28 s to 0.031–0.032 s. Both resident-only workers left the cold libraries independent. Warm libraries still shared all 184,804,755 additional logical bytes in 13 passes, with zero maintenance device reads. [Cold four-worktree trials](resident-file-cold.json) · [Warm four-worktree trials](resident-file-warm.json)

Nine normal-CLI checks covered warm, cold, partial, different and subsequently warmed files, missing or denied kernel support, independent writes, and unchanged behavior on small Cargo artifacts and large Bun files. The native test measures process input blocks separately from the guest device counters above. [CLI cases](file-cli.json) · [Rust source and opt-in installation](https://github.com/MrFruitDude/anton-worktrees/blob/2418836b5aa299e44b3f87acad438480261c2ed3/docs/experimental-cargo.md)

To reproduce these four-volume comparisons with the parent `device.py` harness, use `--worktrees 4 --candidate-policy resident` and the Cargo 1.100.1 corpus. For eager versus resident, use `--baseline eager` with the resident-capable binary. For the whole-file check use `--baseline resident`, pass the earlier resident binary as `--control`, and pass the whole-file version as `--candidate`. Run each with `--cache warm` and `--cache cold`.
