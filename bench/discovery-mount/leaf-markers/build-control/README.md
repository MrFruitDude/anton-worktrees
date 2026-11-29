# Shared Make output after a T3 checkout

This probe uses the official arm64 T3 nightly `v0.1.14-nightly.20261129.5452` on an M1 Mac mini with APFS, Anton RC5 and macOS's native GNU Make 3.81. The fixture has two revisions of a small C program and a tracked rule that compiles `main.c` to a target outside either worktree.

Each disposable T3 profile first checks out revision B and waits for the selected cache to publish. Native Git then checks out revision A, and Make builds a shared executable that prints A. T3 checks out B again into a fresh branch. Default Make runs from B against that same target. A final forced Make build verifies that B prints B. The runner verifies exact checkout content, clean Git status, cache payload clone IDs and Anton's actual seed-hit counter.

With the shared executable at least 2.1 seconds older than the repeated RPC, default Make rebuilt B on stock T3 and Anton RC5, and reused the A executable on T3's built-in cache route. The built-in worktree inherited the older donor mtime. All three routes built B when Make was forced. [Paired raw results](results-2.1.json)

| Route | Default Make after ≥2.1 s | Revision B mtime relative to A output |
| --- | --- | --- |
| Stock T3 | B in both reversed blocks | +2.32 to +2.33 s |
| T3 built-in cache | A in both reversed blocks | −2.36 to −2.35 s |
| Anton RC5 | B in both reversed blocks | +2.35 to +2.40 s |

With no added wait after compilation, both stock checkouts and one Anton checkout had newer source mtimes in the same whole second as the A output. Default Make reused A in those three cases. The other Anton checkout crossed a second boundary and built B. Both built-in cache checkouts kept the older source mtime and reused A. [No-wait results](results-0.json)

A separate native Make control held the B source contents fixed. A source mtime 442 ms newer than the A target in the same second reused A. Moving only the source mtime across the next second boundary produced B. These results apply to the tested Make version, filesystem and shared-output rule. [Native boundary control](boundary.json)

## Reproduce

Use a disposable directory on APFS, the official [T3 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452), Homebrew Git and Node, and an Anton binary built with `cargo build --locked --release --bin strata-worktrees` at `d769c3337cf020c26fab433403de7cf6cbb56adf`. Run from the repository root.

```sh
BENCH="$PWD/bench/discovery-mount/leaf-markers"
python3 "$BENCH/build-control/run.py" --holdout-runner "$BENCH/mac-holdout/run.py" \
  --scratch "$SCRATCH" --t3 "$T3" --t3-archive "$T3_ARCHIVE" --anton "$RC5" \
  --target-age 2.1 --output "$SCRATCH/results-2.1.json"
python3 "$BENCH/build-control/run.py" --holdout-runner "$BENCH/mac-holdout/run.py" \
  --scratch "$SCRATCH" --t3 "$T3" --t3-archive "$T3_ARCHIVE" --anton "$RC5" \
  --output "$SCRATCH/results-0.json"
python3 "$BENCH/build-control/boundary.py" "$SCRATCH"
```
