# Optional decoded-block cache in the V3 read-only mount

A 16 MiB decoded-block cache reduced Zstd calls from **15,026 to 936** while
reading 11 distinct worktree paths for the same 6.91 MB Cargo artifact. The
paths returned 75,974,404 verified bytes in each trial. The cache recorded
9,560 block hits, including 358 donor hits. The archive format stayed V3.

| Mounted workload and pair | Cache off | 16 MiB |
| --- | ---: | ---: |
| Distinct paths, direct I/O, pair 1 | 281.82 ms | 72.64 ms |
| Distinct paths, direct I/O, reversed pair 2 | 293.93 ms | 60.35 ms |
| Disjoint blocks, direct I/O, pair 1 | 144.88 ms | 164.82 ms |
| Disjoint blocks, direct I/O, reversed pair 2 | 172.89 ms | 177.13 ms |
| Distinct paths, kernel buffering on, pair 1 | 449.41 ms | 215.91 ms |
| Distinct paths, kernel buffering on, reversed pair 2 | 671.70 ms | 115.38 ms |

The values sum the timed opens and reads, with byte comparison outside the
timed intervals. The test ran through actual private FUSE mounts. Direct I/O
bypasses the FUSE inode page cache. Buffered tests use the default kernel
cache, and the second pass over the same paths triggered zero FUSE reads
in either arm. Those same-inode rereads directly benefit from the kernel.

The disjoint control selected 2,948 unique blocks across the archive,
with no block reuse. Both arms made 2,714 Zstd calls. The cache retained data
and evicted 802 entries without a hit. The warm native baseline for the
same schedule was 29.68–36.21 ms for the 11 whole files and 19.67–25.24 ms
for the disjoint requests. That is a measured native baseline, while the
mounted comparison intentionally isolates reuse across distinct inodes.

For direct I/O with cross-path reuse, daemon CPU was 220 ms off and 40 ms
on in both pairs. Zstd output fell from 121,057,772 to 7,661,277 bytes and
backing-file payload reads fell from 33,577,621 to 1,957,986 bytes. These
counts describe decoder output and bytes requested from the archive.
Device I/O was outside this test. Per-file p50 was 25.01/25.87 ms off and
3.29/3.12 ms on. The p95 values are in the raw data along with all counts.

The peak cache charge was 7,792,748 bytes for reuse and 16,777,213 bytes
for the disjoint control. Resident high-water RSS for the reuse workload
was 7,788–7,840 KiB off and 15,412–15,476 KiB on. For the disjoint control
it was 7,448–7,544 KiB off and 24,348–24,476 KiB on. The cache charge
counts each decoded allocation plus a fixed per-entry budget, with the
process RSS individually measured. The 16 MiB cap applies to that
accounting rather than all daemon memory.

The optional cache lives in one mount and uses immutable block IDs shared
by files and donor reads. It is off by default. The benchmark uses a
read-only archive that remains immutable for the lifetime of the mount.
This test covers the Linux lab and sampled read patterns. It makes no
claim about native filesystem substitutions or T3 browser latency.

## Reproduce

Run from this directory on Linux with FUSE, user mount namespaces, Rust,
Python 3.11 or newer and the locked dependencies. Set `ARCHIVE` to the
readable V3 archive and `INVENTORY` to the corresponding local inventory.
The measured archive had SHA-256
`419168624b10e02220c74ae2b9e3a16ccd1b0590c1e04c6162aba5bab427e7f8`.
The build reuses the adjacent [V3 decoder source](../delta/src/main.rs).

```sh
export ZSTD_SYS_USE_PKG_CONFIG=1
export CARGO_TARGET_DIR="$SCRATCH/target"
cargo build --release --offline --locked
ANTON_DECODER_PARENT_NS=$(readlink /proc/self/ns/mnt) unshare -Urnm -- \
  python3 -B benchmark.py --binary "$CARGO_TARGET_DIR/release/anton-chunk-mount" \
  --archive "$ARCHIVE" --inventory "$INVENTORY" --output "$SCRATCH/results.json"
python3 -B native-warm.py --archive "$ARCHIVE" --inventory "$INVENTORY" \
  --output "$SCRATCH/native-warm.json"
python3 -B verify.py
```

The last command checks the recorded results. The benchmark mounts only
inside a disposable namespace and tears down its private mount and process
after each arm.

[Raw FUSE results](results.json) · [Warm native results](native-warm.json) ·
[Evidence check](verification.log)
