# Warm T3 thread opens during Btrfs sharing

Official Linux T3 `v0.1.14-nightly.20261129.5452` ran in four isolated profiles over two matched blocks. The second block reversed the order of source-built RC5 and the worker candidate. The browser opened four actual UI routes, checked their rendered transcript markers, then made 24 warm thread opens per profile. T3 made four native worktree checkouts per profile. The worker ran in the background with nice level 15 and idle I/O priority. [Packaged release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452) · [Run records](results.json)

Each of six four-click waves got a fresh watched backlog with four linked worktrees. Each tree held 128 regular files of 128 KiB. Half the files were initially reflinked and half were independent, with positive FIEMAP samples for both starting conditions. The worker enrolled the repository from an empty registry. Every measured maintenance call reported accepting data for sharing. The runner checked tracked contents and clean Git status of all backlog trees after the browser run.

The browser returns its click-to-rendered-marker duration. The elapsed time around each browser command gives conservative bounds for when that measurement was active. The worker interval uses timestamps when the actual executable was observed alive. An overlap requires these inner intervals to intersect and the corresponding worker call to report accepted bytes. This bounds process overlap with a sharing call. It does not time individual deduplication ioctls. Linux `wait4` records worker user and system CPU through exit.

## Results

| Block | Worker | Median warm thread open | Clicks with proven overlap | Worker CPU for six calls |
| --- | --- | ---: | ---: | ---: |
| 1 | RC5 | 151.75 ms | 23/24 | 681.52 ms |
| 1 | Candidate | 95.20 ms | 20/24 | 347.33 ms |
| 2 | Candidate | 97.10 ms | 18/24 | 356.63 ms |
| 2 | RC5 | 102.75 ms | 22/24 | 365.94 ms |

The candidate's median was 56.55 ms lower in block 1 and 5.65 ms lower in block 2. The median candidate-minus-RC5 difference at click positions with proven overlap in both arms was −58.0 ms across 19 positions in block 1 and −7.7 ms across 16 positions in block 2. The all-click medians use every warm click, including clicks without a proved overlap.

All 24 maintenance calls reported 8 MiB of logical ranges accepted by the kernel and 8 MiB of mapped-shared ranges skipped. Each arm preserved source and linked-worktree manifests and clean Git status. All 96 warm opens verified the requested route and rendered transcript. With two profile pairs on one busy six-CPU host, this is underpowered for a stable browser-latency estimate. Clicks in the same profile share browser and host state. The CPU and browser effects varied substantially by block.

## Reproduce

Use the pinned executable hashes in the run records, an isolated Btrfs scratch directory, Chromium and ChromeDriver.

```sh
python3 -B bench/btrfs-ranges/worker-cost/ui/run.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" \
  --rc5 "$RC5_BINARY" --candidate "$CANDIDATE_BINARY" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py) · [Earlier overlap method](../../../discovery-mount/leaf-markers/overlap/README.md)
