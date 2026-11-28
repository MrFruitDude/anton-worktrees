# Linux T3 thread opening

Run from the repository root on Btrfs with Python, Git, GNU cp, filefrag, Chromium and a matching ChromeDriver on PATH.

```sh
python bench/thread_open.py \
  --t3 "$HOME/.t3/runtime/versions/0.1.14-nightly.20261127.5345/t3" \
  --output bench/results/thread-open-linux.json
```

Each trial boots a disposable loopback T3 server and fresh Chromium profile. Four threads reference four independent Git worktrees of the same deterministic 8 MiB fixture. Four transcript histories of 80 messages are inserted into the disposable SQLite projections while the server is stopped. No model run is submitted. The shared arm reflinks the tracked files from the fixture into each existing Git worktree before startup. The JSON preserves filefrag evidence for the same 64 KiB tracked file across all five paths in each trial.

Chromium pairs with the local server. A DOM click on the actual sidebar row starts a browser timer. A frame callback records the first observation of the target thread's unique final message in the viewport. The runner also checks the resulting URL. Each trial discards one warmup per thread and times 40 navigations in round-robin order. p95 uses nearest rank.

These are warm navigations on one Linux machine with a synthetic transcript and a single small Git fixture. Browser animation-frame cadence, machine load and trial order can affect the tails. The benchmark measures UI content visibility after a programmatic click, with no pointer input, first-load, worktree creation or provider latency in the timed interval.

| Trial | Arm | Median (ms) | p95 (ms) |
|---|---|---:|---:|
| 1 | stock | 61.80 | 111.60 |
| 2 | shared | 38.90 | 54.10 |
| 3 | shared | 39.85 | 53.10 |
| 4 | stock | 38.90 | 46.50 |
| Pooled | stock | 44.20 | 100.60 |
| Pooled | shared | 39.40 | 54.10 |

The last stock trial matched the shared trials on median and had the lowest p95. The pooled difference is sensitive to the slower first stock trial and does not establish a reflink speedup.
