# Btrfs generation mounts with fs-verity

For one 77,833,562-byte Cargo archive on Linux x86-64, median mount-to-ready fell from **451.73 to 23.59 ms cold** and **364.23 to 21.36 ms warm**. The first cold open and 4 KiB read took 0.57 ms longer. Both paths returned the same bytes from the same sealed archive and generation. [Raw trials and checks](result.json)

| Measurement | Cold stock | Cold fs-verity | Warm stock | Warm fs-verity |
| --- | ---: | ---: | ---: | ---: |
| Mount to ready, ms | 451.73 (379.14–551.51) | 23.59 (23.50–25.48) | 364.23 (361.49–365.84) | 21.36 (21.33–21.49) |
| Mount main-thread CPU, ms | 366.81 | 21.30 | 360.74 | 20.45 |
| Mount process logical bytes read | 81,525,814 | 3,692,304 | 81,525,814 | 3,692,304 |
| Mount process storage bytes charged | 75,452,416 | 1,441,792 | 0 | 0 |
| First open and 4 KiB read, µs | 412.22 (348.51–604.77) | 983.79 (761.59–1,292.75) | 448.10 (415.50–649.53) | 333.02 (286.21–354.37) |
| First read mount-daemon storage bytes charged | 0 | 20,480 | 0 | 0 |
| First read FUSE delivery | 16,384 B | 16,384 B | 16,384 B | 16,384 B |

Each cell is the median across four fresh mounts per arm and temperature. Order alternated stock-first and fs-verity-first. Cache conditioning requested eviction of the archive for cold trials and pre-read it for warm trials. Host and device caches remained enabled. Mount timing ran from CLI spawn to FUSE readiness. First-read timing starts after that and measures one file open and 4 KiB read. Stock was the downloaded x86-64 alpha.4 package. The candidate was built from integrated source on base commit `78136c3`, with the executable SHA-256 values in the raw data. This measures one archive, host, filesystem and read path. [Alpha.4 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.4)

## Preparation and integrity

The disposable archive copy took 483.27 ms, verity sealing and measurement took 195.34 ms, and the first full close took 614.15 ms. The kernel reported 622,592 bytes of Merkle tree and a 256-byte descriptor. The file's reported 77,836,288 allocated data bytes remained the same. File block counts alone do not account for Btrfs metadata overhead.

Seal an immutable base before a full close or fork. Mount its generation with `anton-checkpoint-mount --generation GENERATION MOUNT SOCKET --verity-fast`. The close records the ordinary byte SHA-256 and the kernel's fs-verity SHA-256 measurement from the same open file. The mount checks the recorded file identity and measures the exact descriptor used to serve the archive. Missing proof, unsupported measurement, or mismatch invokes the full byte hash. Default mounts always run the full byte hash. With fast verification, a media error in an unread extent can surface on access after the mount is ready. Generation receipts require their existing trusted storage and permissions.

The runner checks ordinary byte verification on default mounts, legacy receipts and incorrect verity proofs. Byte-identical replacement files fall back even when separately sealed. Altered data, unreadable files, symlinks, bad receipt checksums and a changed checkpoint with its old trailer are rejected. A genuine OverlayFS copy-up and sparse edit survived `close-next` and reopen on both builds, with matching file digest, mode and nanosecond timestamps, and an unchanged sibling.

## Reproduce

Run on Linux x86-64 with Python 3, user and mount namespaces, FUSE, Btrfs scratch with fs-verity, and a short writable runtime path for the Unix socket. The runner uses the recorded private Cargo archive and manifest, both identified by SHA-256 in the output. It seals only a new disposable copy. Dependencies resolve from this repository.

```sh
python3 -B bench/cargo-outputs/mixed/chunks/managed-close/verified-mount/verify.py \
  --base "$BASE" --inventory "$INVENTORY" \
  --stock-packer "$STOCK/anton-checkpoint" --stock-mount "$STOCK/anton-checkpoint-mount" \
  --candidate-packer "$CANDIDATE/anton-checkpoint" --candidate-mount "$CANDIDATE/anton-checkpoint-mount" \
  --btrfs-scratch "$BTRFS_SCRATCH" --runtime-scratch "$RUNTIME_SCRATCH" --output "$NEW_RESULT"
```

[Runner](verify.py) · [Measured output](result.json)
