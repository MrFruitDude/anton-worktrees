# Packaged checkouts on remounted APFS

Two checkouts from the 100,000-tag fixture added **8.21 MiB with stock Git, 0.26 MiB with alpha.3 and 0.25 MiB with alpha.4**, measured from the fixture before registration to both verified worktrees. This is incremental whole-volume growth. The repository and its Git objects were already present. Counting those bytes gives a different ratio.

| Two creates and first statuses | Stock Git | Alpha.3 | Alpha.4 |
| --- | ---: | ---: | ---: |
| Virtual-device reads (MiB) | 4.98 | 14.36 | 14.37 |
| Virtual-device writes (MiB) | 8.55 | 0.68 | 0.68 |
| Read operations | 315 | 290 | 295.5 |
| Write operations | 318 | 72 | 71 |
| Summed process CPU (ms) | 75.6 | 155.7 | 143.8 |
| Summed command wall time (ms) | 113.3 | 178.1 | 172.8 |
| Reads including registration and warm (MiB) | 4.98 | 22.36 | 22.37 |
| Writes including registration and warm (MiB) | 8.55 | 5.03 | 5.02 |

The bounded scan reduced median CPU by 7.6% against alpha.3 across the two creates and statuses. It delivered essentially the same device bytes. In alpha.4 the first create after remount read 6.36 MiB and its status read 4.00 MiB. The next create read zero device bytes, but its first status again read 4.00 MiB. Stock Git’s first create read 4.98 MiB and both statuses read zero. A scan that uses less memory and CPU can still read the same packed-refs file.

Six blocks covered all six arm orders. Each of the 18 trials used a new private APFS image with 128 files totaling 4 MiB, 100,000 sorted tags and a positive read control. The image was flushed, detached and reattached after preparation. The first create saw a freshly mounted filesystem. The backing host could still cache the image. The second used the same mount. Counters came from the image’s own block driver. Flushes were scoped to its volume and excluded from command time. Fixture creation, validation and the control read were outside workload counters. All 36 worktree manifests passed and each image passed an independent edit and a 1 MiB device-read control. Each Anton package hit the seed 12 times. These counters measure I/O to the virtual filesystem device, not physical SSD wear.

Run on Apple Silicon with APFS, Homebrew Git and the two release binaries. Use an empty scratch directory and absolute paths.

```sh
PYTHONPATH=bench python3 bench/packed-refs/device_apfs.py \
  --baseline "$ALPHA3" --candidate "$ALPHA4" --scratch "$SCRATCH" --output "$SCRATCH/device.json"
```

[Raw device counters and release binary hashes](device.json) · [Runner](device_apfs.py) · [Full timing comparison](README.md)
