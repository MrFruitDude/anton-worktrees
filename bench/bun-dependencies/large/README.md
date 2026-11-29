# Large Bun dependencies on Btrfs

The Rust worker can share single-linked files from 4 to 256 MiB under Bun’s package directory in an experimental build. Btrfs checks each range for equal bytes and retains separate writable inodes. A maintenance pass submits at most 16 MiB in windows up to 4 MiB. The worker records its place between runs. The downloadable alpha.4 compares files up to 4 MiB. [Rust implementation and opt-in instructions](https://github.com/MrFruitDude/anton-worktrees/blob/43c076f8bf1844b6910ace92d296c232da91c0a3/docs/experimental-bun.md)

| 66,123,120-byte synthetic file pair | Alpha.4 shared bytes | Experimental shared bytes | Experimental worker CPU |
| --- | ---: | ---: | ---: |
| Identical | 0 | 66,123,120 | 35.6 ms |
| Last byte differs | 0 | 62,914,560 | 34.6 ms |
| Independent random contents | 0 | 0 | 5.9 ms |

Each arm used an independently written pair on native uncompressed Btrfs. FIEMAP measured data sharing at corresponding logical offsets. Four passes and 16 kernel calls completed the equal pair. The baseline used 6.3 ms of CPU for that case. For unrelated files the experiment stopped after four unequal leading windows. It can leave equal blocks inside or after those windows unshared. Each case ran once per arm. [Per-pass CPU, elapsed time and byte counts](results.final.json)

A replacement or edit invalidated the saved pair identity. A later 8 MiB file still shared in the second pass. A separate run killed the worker after the kernel shared a 4 MiB range but before it committed its new offset. On restart, the worker replayed that window and completed the larger file. Both copies retained their expected bytes and dirty Git state. Symlink, hardlink and special-mode exclusions also passed the existing tests. [Interruption record](interruption.json) · [Reproducible driver](https://github.com/MrFruitDude/anton-worktrees/blob/43c076f8bf1844b6910ace92d296c232da91c0a3/tests/bun_large_maintain.py)

On a compressed Btrfs volume, two 63.06 MiB package files and fixture metadata occupied **64.94 MiB with alpha.4 and 32.76 MiB with the worker** after maintenance on freshly written files. Both routes issued the same 0.20 MiB of virtual-device reads including remount. The worker wrote 76.00–76.35 MiB versus 72.42 MiB and used more CPU. With a cold cache, candidate device reads reached 64.73 MiB. All eight guests passed the independent edit checks. [Before-and-after chart, device counts and reproduction](device/README.md)

A follow-up recognizes already-shared windows. Across two reversed pairs on a cold virtual disk, the second scan read **0.36 MiB**, down from **64.50 MiB** for the previous range worker. Process CPU fell from 211–276 ms to 27–28 ms. The initial sharing still incurs the costs above. The new worker detected same-size edits with restored timestamps and recovered after termination partway through a file. [Before-and-after chart and raw device counts](device/rescan/README.md) · [Edit and recovery checks](rescan/README.md)

In two Linux T3 browser profiles, 12 of 16 timed thread opens overlapped a successful large-file comparison. One pair was faster and one slower. The test exercised first-pass sharing on `43c076f`. [Packaged T3 browser results](browser/README.md)

Build the [experimental Rust worker](https://github.com/MrFruitDude/anton-worktrees/tree/0cf9d604ae6c8c76912ee19535a933694e8559e6) with `cargo build --release --locked`. The installed service uses this feature when `STRATA_BUN_OUTPUTS=1` is set. [Background setup](https://github.com/MrFruitDude/anton-worktrees/blob/0cf9d604ae6c8c76912ee19535a933694e8559e6/docs/experimental-bun.md)
