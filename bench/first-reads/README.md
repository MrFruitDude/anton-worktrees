# First reads from shared Git worktrees

On APFS, Anton can give the first worktree the files Git just wrote while preparing a seed. The filesystem keeps their cached pages attached to the same inodes after the move. Reading 32 MiB before the first Git status took **2.7 ms**, down from **28.3 ms** for a new clone. One seed supplies one such handoff. A remount or a later checkout removed the advantage.

![First application read on APFS and first repeat checkout through packaged T3](first-use.png)

## Keeping the files Git wrote

The Rust prototype seals the verified working files, creates an APFS clone for the permanent seed and reserves the originals for one request. Concurrent requests claim the reserve with an exclusive directory rename. At publication Anton restores checkout timestamps and permissions. Git sees its ordinary blank-stat index and performs its own content checks.

Four matched pairs used a 32 MiB fixture on an M1 Mac mini running macOS 27.0.1 and Apple Git 2.54. Each trial had its own APFS disk image. The seed was created after remounting. Two pairs read the data before running status and two ran status first. The full-cycle numbers sum timed operations within each trial, including registration, warming, creating the first worktree, reading it and running status. Device bytes include metadata and exclude fixture creation. They measure the virtual disk.

| Median | Plain Anton | Handoff |
| --- | ---: | ---: |
| Full first read before status, two pairs | 28.3 ms | 2.7 ms |
| Full cycle, four pairs | 551 ms | 492 ms |
| Full-cycle process CPU | 369 ms | 369 ms |
| Full-cycle device reads | 128.2 MiB | 96.2 MiB |
| Full-cycle device writes | 32.5 MiB | 32.5 MiB |
| Resident payload at publication, four pairs | 0 of 32 MiB | 32 of 32 MiB |

The full cycle improved in all four pairs. The next worktree used the ordinary clone path and took about 27 ms to read. After a remount between seed creation and use, both paths had zero resident pages and took about 27 to 28 ms to read first. Stock Git in the separate setup control took 219 ms for the one-checkout cycle. Seed preparation costs matter for a repository used once. [Writer trials](writer-apfs.json) · [Stock and prewarming controls](standby-apfs.json)

With 1,024 files of 4 KiB each, median full-cycle time fell from 1,487 to 1,452 ms. Holding the unclaimed reserve cost an extra **248 KiB** of APFS volume space. In a separate control, reading the permanent seed before cloning left zero payload pages resident in the destination. Reading a spare clone in advance worked when its inodes were moved into the worktree, but filling the spare required an explicit 32 MiB read. The handoff reuses pages from the existing warm operation. [Small-file volumes](writer-small-apfs.json) · [Prewarming controls, including the unused refill](standby-apfs.json)

Six four-request races gave exactly one caller the reserved inodes each time. All 24 creates hit the cache. Ordinary Git detected a same-size edit with restored mtime and ctime checks disabled. The tests also staged and reset an edit, checked peer and seed contents, and cleared the cache with an unclaimed or a consumed reserve. These are research patches. Process death during a claim and upgrades with an outstanding reserve remain unqualified. [Controls](controls.json) · [Control runner](controls.py)

## Asking the kernel to read ahead

A second Rust experiment requested up to 8 MiB per eligible file and 32 MiB per worktree using Darwin `F_RDADVISE` or Linux `POSIX_FADV_WILLNEED`. Each isolated device had four concurrent checkouts of the same 32 MiB fixture. After a fixed 250 ms observation window, the harness measured resident pages without faulting them in, read 1 MiB from one worktree and all 32 MiB from another, then ran native Git status on all four. Six counterbalanced blocks per host covered 144 verified checkouts. All 96 managed requests hit their seeds.

| Host and route | Four creates | Read 32 MiB | First status on four | Timed foreground work | Reads before opening any file |
| --- | ---: | ---: | ---: | ---: | ---: |
| APFS, stock Git | 247 ms | 2.4 ms | 65 ms | 314 ms | 32.2 MiB |
| APFS, plain Anton | 69 ms | 23.9 ms | 117 ms | 212 ms | 0.1 MiB |
| APFS, read ahead | 123 ms | 2.4 ms | 66 ms | 191 ms | 128.1 MiB |
| Btrfs, stock Git | 648 ms | 5.0 ms | 160 ms | 774 ms | 33.9 MiB |
| Btrfs, plain Anton | 119 ms | 234.8 ms | 717 ms | 1,083 ms | 0.1 MiB |
| Btrfs, read ahead | 393 ms | 5.1 ms | 237 ms | 635 ms | 128.1 MiB |

Foreground totals are medians of per-trial sums for creation, the two reads and status. They exclude the fixed observation window, seed preparation, test instrumentation and flush waits. Including preparation in the virtual-device counters, APFS read about 192 MiB on both Anton routes versus 32 MiB with Git. Btrfs read about 128 MiB on both Anton routes versus 34 MiB with Git. Btrfs create-plus-status child CPU rose from 750 to 940 ms with read-ahead. APFS went from 625 to 610 ms. Warming all four worktrees spends I/O even when nobody uses them. [APFS raw trials](advice-apfs.json) · [Btrfs raw trials](advice-btrfs.json)

## Packaged T3

The M4 Max MacBook ran T3 nightly `.5413` on 6,001 public T3 source files, using one authenticated WebSocket per disposable profile. Two reversed blocks produced 40 checksummed worktrees, 32 warm browser opens per route and 2 first repeats per route. Cache hit and inode checks distinguished the first handoff from later ordinary clones. An edit was visible in the edited worktree and the other worktrees and source retained their original content.

| Route | First repeat create | Later repeat creates | First external status after a repeat | Warm thread open, median / p95 |
| --- | ---: | ---: | ---: | ---: |
| Stock Git | 885 ms | 1,011 ms | 262 ms | 31.7 / 45.3 ms |
| T3 built-in cache | 197 ms | 213 ms | 28 ms | 30.5 / 38.6 ms |
| Plain Anton | 1,545 ms | 1,579 ms | 26 ms | 30.5 / 39.8 ms |
| Read ahead | 1,443 ms | 1,474 ms | 25 ms | 31.3 / 40.6 ms |
| First handoff | 890 ms | 1,570 ms | 26 ms | 32.1 / 39.9 ms |

The handoff took 887 and 893 ms in the two profiles. Native T3 used 198 and 196 ms. Stock took 806 and 964 ms. Handoff cache readiness after the cold response took about 1.31 s, against 1.36 s with plain Anton. These samples establish a first-repeat gain over Anton and leave the upstream integration target open. [Packaged T3 results](t3-mac.json)

In a separate diagnostic run, Git Trace2 recorded `update-index -q --refresh --force-write-index` under both stock T3 and its built-in cache. Several later invocations refreshed an index copy. Enabling Git trace environment variables made the Anton eligibility check fall back, so the timed comparisons above ran with tracing disabled. All routes retained the app’s refresh logic. [Trace arguments and durations](refresh-trace.json) · [T3 source at the packaged revision](https://github.com/pingdotgg/t3code/blob/e5e6ac0e2c6d464db7280af67f343e10c6b621d7/apps/server/src/vcs/GitVcsDriverCore.ts#L6488)

## Reproduce

Build the control with `cargo build --locked --release` from Anton commit `f0e760c5bc6896dcdcf21f9de13829f3e69ad442`. Build each candidate in a separate checkout of that commit. Apply [writer.patch](writer.patch) for the handoff, [standby.patch](standby.patch) for the earlier spare-clone control, or the platform read-ahead patch for that experiment. The writer patch includes the spare-claim code. The runners supply its experimental environment settings inside private fixtures. [APFS read-ahead patch](advice-apfs.patch) · [Btrfs read-ahead patch](advice-btrfs.patch)

From the public repository root, set `SCRATCH` to a new private directory. Set `WRITER`, `SPARE`, `CONTROL` and `ADVICE` to the absolute paths of the corresponding executables. The Python harnesses require Python 3.11 or newer.

```sh
export PYTHONPATH="$PWD/bench:$PWD/bench/packed-refs:$PWD/bench/concurrent-checkout"
python3 bench/first-reads/standby.py "$WRITER" "$SCRATCH/writer.json" \
  --arms fresh-clone fresh-handoff evicted-clone evicted-handoff
python3 bench/first-reads/standby.py "$WRITER" "$SCRATCH/small-files.json" \
  --files 1024 --size 4096 --arms fresh-clone fresh-handoff
python3 bench/first-reads/standby.py "$SPARE" "$SCRATCH/spare.json"
python3 bench/first-reads/controls.py "$WRITER" "$SCRATCH" "$SCRATCH/controls.json"
python3 bench/concurrent-checkout/device_trials.py --advice --old "$CONTROL" \
  --new "$ADVICE" --git /usr/bin/git --scratch "$SCRATCH" --out "$SCRATCH/advice-apfs.json"
```

On Linux, use the [isolated VM runner](../concurrent-checkout/run_vm.py) with `--advice`, `--old "$CONTROL"`, `--new "$ADVICE"` and its Git, QEMU, BIOS, kernel, scratch and output paths. It creates one fresh Btrfs disk per observation. The positive-control read on each disk must register at least 1 MiB.

For the app workload, create a copy of the public T3 harness with the following command, then run [app.py](app.py) with the pinned T3 binary, [fixture and checks](../results/checkout-macos-rc4-5413/README.md), the three Rust binaries, Chromium, ChromeDriver and Node. The script’s `--help` lists the paths. The source fixture has Git tree `b9fd7825cf27b09c946322d8f54d52884813154b`.

```sh
patch -s -o "$SCRATCH/measured.py" bench/t3_builtin_cache.py < bench/first-reads/rpc.patch
export PYTHONPATH="$SCRATCH:$PYTHONPATH"
python3 bench/first-reads/app.py --help
```
