# Seeded virtual-device I/O at 0.2.0-rc.1

Across four matched pairs on each filesystem, Anton wrote **47.8% fewer bytes on APFS** and **41.7% fewer on Btrfs** than stock Git. In every RC trial the first clean status on each of four worktrees read its 16 MiB payload. These reads raised combined device traffic **16.9% on APFS** and **17.4% on Btrfs**.

| Filesystem | Arm | Read bytes | Write bytes | Combined bytes | Read ops | Write ops | Combined ops |
|---|---|---:|---:|---:|---:|---:|---:|
| APFS | Stock Git | 0 | 103,786,496 | 103,786,496 | 0 | 1,067.5 | 1,067.5 |
| APFS | Anton RC | 67,108,864 | 54,196,224 | 121,305,088 | 2,048 | 750.5 | 2,798.5 |
| Btrfs | Stock Git | 0 | 113,659,904 | 113,659,904 | 0 | 958 | 958 |
| Btrfs | Anton RC | 67,108,864 | 66,306,048 | 133,414,912 | 512 | 1,311.5 | 1,823.5 |

Each cell is the median of four whole runs. Combined counts sum reads and writes within each run before taking its median. Write operations fell **29.7%** on APFS and rose **36.9%** on Btrfs. Combined operations rose **162.2%** and **90.3%**, respectively.

## Donor sharing and Git status

- **Btrfs.** Immediately after creation, FIEMAP showed all 16,777,216 payload bytes shared from source to target and from seed to target on all 16 RC checkouts. The earlier release recorded zero source-to-target overlap. Registration and warmup added 12,288 unique file-data bytes over the source baseline in every RC run, down from 16,789,504 in every earlier run. This allocation metric excludes filesystem metadata.
- **Git status.** Clean status accounted for all 67,108,864 RC device-read bytes in every run on both filesystems. The following checksum reads were served from cache. All 32 Anton checkouts hit the seed, matched their paired Git checksums, started clean and reported exactly the two appended files as modified. Same-size edits fall outside this fixture.
- **Historical comparison.** At `c2bef6b`, Anton's median combined traffic was 122,402,816 bytes and 2,672.5 operations on APFS, and 134,359,040 bytes and 1,760 operations on Btrfs. The RC slightly reduced combined bytes relative to that earlier measurement. Stock Git still transferred fewer bytes in every current pair. [Earlier release evidence](device-io.md)

## Method and provenance

The unmodified benchmark created four detached worktrees per arm from 128 deterministic 128 KiB files. Totals include source preparation, registration and seed warmup where applicable, creation, clean status, checksum read, two private edits, dirty status, idle time, maintenance and Linux seed cleanup. Each arm used a fresh image and flushed only its fixture volume. Every device passed a 1 MiB write and uncached-read control before measurement.

Linux used a networkless two-vCPU KVM guest and dedicated Btrfs virtio disk counters. macOS used a private APFS image and its whole-disk I/O Registry counters. Git was 2.56.0 on Linux and Apple Git 2.54.0 on macOS. The measured bytes and operations are virtual-device traffic. Physical SSD wear and T3 latency were outside the experiment.

Both executables were freshly built with `cargo build --release --locked --offline` in new private target directories. Both builds used the same full-repository `git archive --format=tar` of commit `00d06ef379ba305ec2b857addba152d115a77f4d`.

| Artifact | SHA-256 |
|---|---|
| RC source archive | `6b6511975890f687cc59840475496aaf6d9bc42f9a4b1c1d0213f5bbf9c80a69` |
| Linux x86-64 binary | `a845947a4b17aca8a1e84be65e0f713a1aea8613a729cb0f9990e463c93c53e9` |
| macOS arm64 binary | `1577a030942c1d284d6d2b86ab50a2946811321eedadd6f58930244a7c8db873` |

The raw runs contain phase counters, trial order, checksums and counter controls. [APFS](device-io-rc-apfs.json) · [Btrfs](device-io-rc-btrfs.json) · [Benchmark](../device_io.py)
