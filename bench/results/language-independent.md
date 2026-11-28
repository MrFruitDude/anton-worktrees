# Independent native transfer benchmark

Six matched copy/clone pairs per language on each native filesystem. Each pair used separate fresh destinations. A fixed seed shuffled language order each round and balanced copy-first and clone-first at three pairs each per language.

| Host | Language | Copy median (ms) | Clone median (ms) | Median paired copy ÷ clone | Paired range |
|---|---|---:|---:|---:|---:|
| Linux x86_64 / Btrfs | C | 491.01 | 67.63 | 2.32× | 1.22–9.56× |
| Linux x86_64 / Btrfs | Rust | 537.84 | 459.89 | 1.35× | 0.28–3.28× |
| Linux x86_64 / Btrfs | Go | 133.88 | 144.93 | 1.83× | 0.27–5.61× |
| macOS arm64 / APFS | C | 18.97 | 8.65 | 2.14× | 1.93–8.28× |
| macOS arm64 / APFS | Rust | 19.31 | 8.83 | 2.23× | 1.72–9.99× |
| macOS arm64 / APFS | Swift | 19.17 | 8.88 | 2.17× | 0.25–2.29× |

The runners use independent language implementations with 64 KiB buffered copies, Linux FICLONE or macOS clonefile, mode and mtime preservation, and POSIX fsync per file. Timings include subprocess startup and exit. Each process reports OS-accounted I/O bytes. The harness also records CPU time, peak RSS and block operations via wait4.

All 72 timed runs passed SHA-256, size, mode, mtime, ownership, and per-file write-isolation checks on the same warm 56-file, 39,944,192-byte fixture. The fixture digest matches the prior shared-C experiments. Linux also checked xattr names on this xattr-free fixture and reported all fixture data shared after clone and zero after copy. APFS physical sharing was unmeasured.

Both hosts had background load. One-minute load at measurement start/end was 1.97/2.19 on six Linux logical CPUs and 24.01/22.33 on 14 Mac logical CPUs. No sibling benchmark process was observed in the pre-run checks. The broad matched ranges limit language ranking. Go substituted for Linux Swift after checks found neither a preinstalled toolchain nor a cached container. No toolchain download was made.

- Independent runs [Linux](language-linux-btrfs-independent.json) and [macOS](language-macos-apfs-independent.json)
- Historical shared-C runs [Linux](language-linux-btrfs.json) and [macOS](language-macos-apfs.json)
