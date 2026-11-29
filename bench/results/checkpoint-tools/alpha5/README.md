# Published Linux checkpoint alpha.5

Both native release jobs extracted their own package and exercised normal mounts plus kernel-verified mounts on a disposable ext4 filesystem. Both downloads matched their published SHA-256. A second host ran the downloaded x86-64 tools on ext4 and Btrfs. [Release and downloads](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.5) · [x86-64 and ARM64 release jobs](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46319403061)

| Published packages, 77.83 MB Btrfs archive | Alpha.4 full scan | Alpha.5 with fs-verity |
|---|---:|---:|
| Cold mount to ready | 369.30 ms | 23.80 ms |
| Cold first open and 4 KiB read after mount | 0.42 ms | 0.85 ms |
| Cold mount plus first open and read | 369.77 ms | 24.60 ms |
| Cold storage reads charged to mount startup | 77,787,136 B | 4,046,848 B |
| Cold mount main-thread CPU | 364.83 ms | 20.93 ms |
| Warm mount to ready | 357.97 ms | 21.42 ms |

The same sealed file and checkpoint backed both arms. Each median covers four alternating pairs. The combined row sums the two measured phases within each sample before taking the median. It excludes time spent recording counters between phases. Cold conditioning evicted the archive's file pages. Device cache was uncontrolled. Copying this trial's private base took 371 ms and enabling fs-verity took 190 ms. The hash tree occupied 622,592 bytes plus a 256-byte descriptor. Kernel verification can report a media error when the affected page is first accessed. The full scan remains the default. [Raw release trials, substitutions, permissions and edit checks](verity.json) · [Reproduce](../../../cargo-outputs/mixed/chunks/managed-close/verified-mount/README.md)

Four builds in packaged T3 across two generations produced byte-identical executables and the same stdout. The runner verified that all three generation reopens actually took the fs-verity path. It also checked each worktree's file hashes, attributes, branch and clean status. This checks compiler compatibility across a sealed generation restart. The paired timing table measures the mount tool directly. [Packaged T3 run](t3.json) · [T3 harness](../../../cargo-outputs/mixed/chunks/managed-close/t3-terminal/verify.py)

The full bundled lifecycle suite passed with a sealed base on Btrfs and the full-hash fallback on unsealed ext4. Private edits and writable rollback isolation passed in both. [Sealed results](sealed.json) · [Unsealed results](plain.json)
