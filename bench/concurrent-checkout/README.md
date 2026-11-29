# Four agents creating worktrees at once

A shared read lock lets parallel Git worktrees clone the same prepared Anton seed. On an existing parent directory, **96 of 96 concurrent checkouts used the seed** across Linux Btrfs and macOS APFS. The alpha.4 control served 27 of 96. Every worktree had the expected HEAD and file checksums, and an edit stayed local to its worktree. The change uses ordinary system Git. [Rust implementation](https://github.com/MrFruitDude/anton-worktrees/commit/f0e760c5bc6896dcdcf21f9de13829f3e69ad442)

![Median time and incremental payload allocation across a burst of four 32 MiB worktrees on Btrfs and APFS](four-checkouts.png)

## Local Git

Each row covers six bursts of four creates. All six orderings of stock Git, alpha.4 and the shared-lock build ran once per workload and host. All commands in a burst started behind a common barrier. Each reported time is the median time to finish the whole burst. The second phase launched four ordinary Git statuses together. CPU sums the children’s CPU across both phases. The native runs used Homebrew Git 2.52.0 on a Mac mini and Git 2.56.0 on Btrfs.

| Four 32 MiB worktrees | Route | Create | Create + first status | CPU for both | Extra tracked file data |
| --- | --- | ---: | ---: | ---: | ---: |
| Btrfs | Stock Git | 362 ms | 768 ms | 896 ms | 128 MiB |
| Btrfs | Alpha.4 | 350 ms | 828 ms | 789 ms | 80 MiB |
| Btrfs | Shared lock | 63 ms | 472 ms | 553 ms | 0 MiB |
| APFS | Stock Git | 74 ms | 167 ms | 565 ms | 128 MiB |
| APFS | Alpha.4 | 94 ms | 227 ms | 584 ms | 96 MiB |
| APFS | Shared lock | 64 ms | 190 ms | 707 ms | 0 MiB |

The 32 MiB tree contained 32 files. On the smaller fixture of 128 files and 8 MiB, median Btrfs creation dropped from 88 ms with alpha.4 to 44 ms. Stock took 58 ms. After first status the ranking changed to 161, 135 and 104 ms, respectively. On APFS the smaller fixture took 91, 71 and 54 ms to create. The CPU cost on macOS and dependence on workload size keep this change experimental. [Btrfs 32 MiB](linux-large.json) · [APFS 32 MiB](mac-large.json) · [Btrfs 8 MiB](linux-small.json) · [APFS 8 MiB](mac-small.json)

Zero extra tracked file data means all working file contents reused existing extents or APFS data streams. The baseline already contained the source and, on managed routes, its prepared seed. Directory entries, file metadata and Git indexes still occupy disk. Btrfs extents were queried with FIEMAP; APFS allocation grouped equal clone IDs on the same mounted volume. Warm-up and checksum verification ran outside the timed CLI bursts.

## Device I/O

A separate run used the 32 MiB workload on nine remounted APFS images and nine fresh Btrfs virtual machines. Each arm ran three times. Totals include seed preparation, creation and four first statuses. All 72 worktrees passed checksums and edit isolation. Every independent 1 MiB read control registered at least 1 MiB on its fixture device. These counters describe the virtual disks, including filesystem metadata.

| Host | Route | Read MiB | Written MiB | Read ops | Write ops |
| --- | --- | ---: | ---: | ---: | ---: |
| Btrfs | Stock Git | 33.9 | 130.0 | 44 | 168 |
| Btrfs | Alpha.4 | 66.0 | 131.1 | 74 | 272 |
| Btrfs | Shared lock | 128.1 | 34.2 | 135 | 184 |
| APFS | Stock Git | 32.2 | 128.4 | 600 | 188 |
| APFS | Alpha.4 | 128.2 | 129.1 | 1,068 | 274 |
| APFS | Shared lock | 192.1 | 32.7 | 1,801 | 134 |

Stock Git had the payload in the page cache after writing it. Each additional seeded checkout had a new file identity, so the first native status read it. Conditions mattered for time as well. On the four-vCPU Btrfs guests, create plus status took 1,207 ms with the shared lock, 1,452 ms with alpha.4 and 849 ms with stock Git. A blanket speed claim would contradict these runs. [Guest Btrfs measurements](device-linux.json) · [Mac mini APFS measurements](device-mac.json)

### Combining the shared lock with APFS content verification

On a separate MacBook, all four routes ran on four remounted volumes each. The test added two ordinary application reads after the four statuses, one 1 MiB file in the first worktree and the full 32 MiB second worktree. The combined route used the experimental Git comparator. All 64 checkouts passed. Each combined-arm trial confirmed 128 successful comparisons, four concurrent shared-lock hits and a positive control on its virtual device.

| Median | Stock Git | Alpha.4 | Shared lock | Shared lock + verifier |
| --- | ---: | ---: | ---: | ---: |
| Four creates + four first statuses | 289 ms | 348 ms | 169 ms | **133 ms** |
| Child CPU for those commands | 426 ms | 419 ms | 467 ms | **277 ms** |
| Device reads including setup and application reads | 32.2 MiB | 128.2 MiB | 192.1 MiB | 97.1 MiB |
| Device writes in the same phases | 128.4 MiB | 129.2 MiB | 32.7 MiB | **32.7 MiB** |
| Read one file after status | 0.15 ms | 0.16 ms | 0.18 ms | 1.45 ms |
| Read the full second checkout after status | 2.36 ms | 2.36 ms | 2.43 ms | 24.08 ms |

A full open recovered some of the reads the verifier saved during status. The application still read ordinary files directly. This branch alone requires no changes to Git. The combined measurement also requires the volume-bound verifier and its modified Git. [MacBook raw data](combined-apfs.json) · [Verifier, removable-volume controls and packaged holdout](../apfs-generation-refresh/README.md)

## Packaged T3 on Linux

The packaged nightly `.5413` received four simultaneous authenticated requests over four already-open WebSocket connections. Each profile began with a prepared private seed, an empty T3 checkout directory hierarchy and no user data. It ran two bursts of four. Neither route altered the T3 application. The burst into an existing project directory produced 8/8 shared-lock hits across two profiles and added zero tracked file data. Alpha.4 produced 4/8 and added 64 MiB in each burst. Stock added 128 MiB per burst. Times varied considerably. For the second burst the shared build took 393 and 1,366 ms, versus 1,031 and 453 ms stock. [48 creates, branches, bytes and edit controls](linux-t3.json)

In both fresh shared-lock profiles, only one of the first four creates used the seed. All four targeted the same missing parent directory. Anton publishes a previously missing directory tree by exclusive rename, and the others continued through Git. A separate experiment prepared just T3's private project directory when its first create arrived. Directory preparation was charged inside the actual RPC, with the same Git wrapper on the matched control. Both first bursts then hit the seed on all four requests and added zero tracked file data. Times for the first burst were 3,465 and 844 ms, versus 1,939 and 1,762 ms with the shared-lock control. The timing winner reversed. All 48 checkouts passed. [Private-parent trials](linux-t3-parent.json)

## Compatibility and reproduction

Checkout takes a shared `flock` on the sealed cache. Warming and pruning still require exclusive access. A held reader permitted another seeded checkout and prevented a clear. A held writer sent creation through ordinary Git. When two processes requested the exact same destination, precisely one succeeded and the remaining registration and bytes were correct on each platform. Linux passed 35 native Rust tests. macOS passed 31 plus the separate native resource-fork test with a generated compressed fixture. Six native CI targets built successfully. [Focused patch and regression test](https://github.com/MrFruitDude/anton-worktrees/commit/f0e760c5bc6896dcdcf21f9de13829f3e69ad442.patch) · [CI builds](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46229316864) · [Native checks](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46229316898)

Build alpha.4 (`48314d4`) and the [shared-lock branch](https://github.com/MrFruitDude/anton-worktrees/tree/experiment/concurrent-seed-readers) with `cargo build --release --locked` and independent target directories. Use a scratch directory on native Btrfs or APFS. The app runner requires Node, packaged T3 and Linux Btrfs. For the device tests use a KVM host with QEMU, virtio, Btrfs, ext4, Git, SQLite and Python, or use Apple Silicon APFS with Homebrew Python and Git. Supply full paths to both builds and the named executables.

```sh
study=bench/concurrent-checkout
export PYTHONPATH="$PWD/bench:$PWD/bench/packed-refs"
python3 -B "$study/reader_trials.py" --git "$GIT" --old "$ALPHA4" --new "$SHARED" \
  --scratch "$SCRATCH" --output "$SCRATCH/cli.json" --files 32 --file-bytes 1048576
python3 -B "$study/app_trials.py" --git "$GIT" --old "$ALPHA4" --new "$SHARED" \
  --scratch "$SCRATCH" --t3 "$T3" --node "$NODE" --out "$SCRATCH/rpc.json"
```

Add `--parent-study` with a new result path for the private-parent comparison. [APFS device runner](device_trials.py) · [Btrfs VM launcher](run_vm.py) · [Summary calculations](summary.py) · [Chart source](chart.py)
