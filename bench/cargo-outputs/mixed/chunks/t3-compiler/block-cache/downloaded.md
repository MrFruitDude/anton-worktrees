# Downloaded alpha.2 x86-64 holdout

All 32 T3 terminal builds reproduced the source-build FUSE and decoder counters, path by path. Each four-build series returned 23,580,936 B through FUSE in 204 requests. The cache reduced stored archive bytes from 11,946,096 B to 2,170,646 B and zstd decodes from 5,320 to 976. The first worktree populated the cache. The three later worktrees each recorded 694 cross-item hits, zero stored archive bytes and zero zstd decodes.

| Elapsed milliseconds, median (range) | Cache off | Cache on |
| --- | ---: | ---: |
| First compile and link | 74.87 (71.27–84.90) | 71.57 (70.42–72.18) |
| Later compile and link | 74.68 (70.63–101.85) | 56.08 (54.06–70.25) |
| First command to terminal result | 115.58 (112.03–131.53) | 112.24 (111.03–112.96) |
| Later command to terminal result | 116.75 (111.89–146.85) | 96.90 (94.51–115.03) |

The local source-build medians for later compile and link were 92.48 and 60.64 ms. The downloaded build reproduced the archive-work reduction under a different timing distribution. The daemon used 70–80 ms CPU per series with the cache off and 10–30 ms with it on, at 10 ms accounting resolution. Peak daemon RSS was 7,652–7,704 KiB and 14,912–14,964 KiB, respectively. Linux charged zero physical storage read bytes during the measured compiles in both arms.

Every executable matched the source-build SHA-256 and printed exactly `98\n`. Each arm verified 642 artifact hashes, four distinct lower and merged inodes, four clean Git worktrees, and private copy-up isolation. All disposable mounts and profiles were removed. [Raw measurements](downloaded.json)

## Release provenance

The holdout used the published x86-64 Linux bundle at tag `checkpoint-v0.1.0-alpha.2` (commit `5c8637e`). Its SHA-256 matched both the published checksum file and GitHub's asset digest. Both executables were compared byte-for-byte with the corresponding tar members before the run. [GitHub release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.2)

| File | SHA-256 |
| --- | --- |
| x86-64 release bundle | `39f87dc99a8e60a0f9b160708edcd1d2743fea4155693e88131ee7912aac1b90` |
| Downloaded `anton-checkpoint` | `29bbc00be44c6db465937e2b50615a236d4acd6f32f8cc8a9f302fede7863f3c` |
| Downloaded `anton-checkpoint-mount` | `ac138ede136756ed4e9990af67e6fa8a2f5bde46e8dcba10198a9da9e2aaeff2` |

The original [local source-build run](result.json) recorded packer SHA-256 `9f50926d17ad94cf16b991b75c242f7d9c9f730e24f2708437f8498715f8a096` and mount SHA-256 `ece27cdd5f43154acd6e7b4c54cc34a8b45b5b8051e69496d93e39d0eee97a69`. This holdout used the downloaded binaries in both arms.

The same [runner](verify.py) used four matched pairs on Linux ext4, with four initially unread worktree paths in each fresh mount. It rotated the first worktree and alternated which policy ran first. Packaged T3 `0.1.14-nightly.20261127.5345` ran one normal compile, link, and execution per path in separate terminals.
