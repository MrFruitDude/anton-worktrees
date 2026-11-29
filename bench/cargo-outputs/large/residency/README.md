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
