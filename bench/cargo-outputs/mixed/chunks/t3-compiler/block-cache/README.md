# Decoded block reuse across Linux worktrees

![Backing archive reads and compiler time in four consecutive worktrees](block-cache.png)

A fresh FUSE inode in a second worktree still needs its own file pages. The opt-in `--block-cache` flag lets the checkpoint daemon serve those requests from decoded archive chunks retained from another worktree. The cache uses immutable archive chunk IDs, while each worktree keeps its own inode and writable OverlayFS layer.

## Results

In all four matched pairs, the cache eliminated archive reads and decoding after the first of four builds. Each later worktree still made 51 FUSE requests and received 5,895,234 bytes. The daemon served those bytes from its cache, with 694 cross-item hits per later worktree.

| Per four-build series | Cache off | Cache on |
| --- | ---: | ---: |
| FUSE payload returned | 23,580,936 B | 23,580,936 B |
| Stored archive bytes read | 11,946,096 B | 2,170,646 B |
| Zstd decodes | 5,320 | 976 |
| Daemon CPU, range | 60–80 ms | 20–30 ms |
| Daemon peak RSS, range | 7,764–7,848 KiB | 15,028–15,088 KiB |

The cache retained 7,418,420 charged bytes and 996 entries. Retained data filled during the first build and served the other three without eviction. The median first compile and link took 98.28 ms with the cache off and 78.75 ms with it on. Later compiles took 92.48 ms and 60.64 ms, respectively. Later command-to-terminal result medians were 138.14 ms and 101.92 ms, with observed ranges of 111–684 ms and 97–313 ms.

All 32 executables had the same SHA-256 and printed exactly `98\n`. Each arm verified 642 artifact hashes, four clean Git worktrees and one private copy-up that left the lower and sibling bytes intact. [Raw measurements](result.json)

## Method

Four matched pairs ran packaged T3 `0.1.14-nightly.20261127.5345` on Linux ext4. Each arm opened a fresh FUSE daemon and disposable T3 profile. The trial ran normal `rustc --extern` commands from separate terminals in four Git worktrees. Each worktree contained the same verified release `zerocopy` library under a different lower and merged inode. Pairs reversed which policy ran first and rotated which inode was read first. Both arms used the same binary with `--decode-stats` and read on demand.

The LRU retains decoded allocations up to 8 MiB including a 128-byte accounting allowance per entry, with a separate 1,024-entry cap. That budget covers retained allocations. The measured daemon RSS also includes decoder workspace, mount data, and allocator overhead. The kernel still keeps file pages for each inode.

The daemon's stored archive bytes count bytes passed to the decoder from the archive file. The FUSE byte counter counts payload returned to the kernel. Linux charged zero storage read bytes to the daemon during the measured compile series. The archive may be resident after mount setup. CPU measurements use process accounting at 10 ms resolution. This tests one dependency and this sequence of four builds.

Plain mounts and cache-only mounts kept the existing four-field telemetry schema. The separate `--decode-stats` flag reports archive and cache counters. Checkpoint tests covered peer references, novel bytes, empty output, eviction, oversized blocks, and failed decodes.

## Reproduce

Build the Linux checkpoint kit from a checkout that includes `--block-cache`. Use the same recorded Cargo inventory, V5 archive, packaged T3 and compatible Rust toolchain. The runner creates disposable local state in a loopback-only network namespace.

```sh
python3 -B verify.py --t3 "$T3" --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --tool "$CHECKPOINT_PACKER" --mount-binary "$CHECKPOINT_MOUNT" \
  --rustc "$(rustup which rustc)" --scratch "$SCRATCH" --output result-new.json
```

The public x86-64 binaries reproduced the read and decode counts in a second set of 32 builds. [Downloaded package, compiler timings and checksums](downloaded.md)
