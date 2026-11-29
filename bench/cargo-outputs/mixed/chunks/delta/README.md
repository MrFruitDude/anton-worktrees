# One-hop Zstd references for Cargo artifact archives

This offline Linux lab starts from the [trained dictionary sweep](../dictionary/README.md). Both arms use 4 KiB target gear chunks, zstd level 12, the same self-contained trained dictionary, and the complete pinned 1,480-artifact corpus. Exact deduplication still compares bytes after locating a chunk hash.

For each new chunk, the delta arm scans 8-byte windows and retains at most 48 content-dependent anchors. An anchor with nine earlier donors is ignored. Candidates must share at least two retained anchors. The two highest-scoring earlier independently decodable chunks are tried as raw Zstd dictionaries. The index writes a single short reference only when the resulting payload and reference are smaller than independent storage. An archive-open check rejects forward or nested references. The donor is decoded independently, so each delta chunk needs at most one additional chunk decode. Neither arm has a decoded donor cache.

Pack times include training, donor search, compression, metadata and flush. Verification decodes and SHA-256 checks every artifact, then checks 1,024 deterministic random ranges with warm reads and archive-only advised-cold reads. A delta cold read advises discarding both the child and donor data pages. Cache advice does not establish device-cache state. The experiment measured neither T3 latency nor writable filesystem behavior.

## Results

| Measurement | Independent chunks | One-hop references |
| --- | ---: | ---: |
| Archive file bytes | 109,040,467 | 88,266,513 |
| Accepted delta chunks | 0 | 32,034 |
| Pack wall time | 79.78 s | 158.36 s |
| Pack CPU time | 56.07 s | 134.81 s |
| Full decode and SHA-256 | 16.36 s | 17.60 s |
| Warm random range p50 / p95 | 18.83 / 38.62 µs | 28.84 / 69.23 µs |
| Advised-cold random range p50 / p95 | 29.18 / 1146.87 µs | 26.98 / 70.00 µs |

The one-hop archive was **19.1% smaller** than the same-format control. The final archive occupied **88,272,896 bytes** on ext4 based on its 512-byte block count. The separate compressed Btrfs stock run retained **about 892 MB** across the native volume, about **10.1×** the ext4 archive file's reported allocation. The Btrfs count includes ordinary file data, filesystem metadata and system allocation. The ext4 count is for one read-only archive file. The advised-cold tail varied sharply across sequential, single-run trials and does not establish a cold-read speedup. [Ext4 allocation witness](delta-allocation.log) · [Btrfs reference](../../README.md)

## Reproduction

Build the release executable in this directory with `cargo build --release --locked`. Run the sweep with the [mixed study inventory](../../inventory.py) and a disposable directory on your data disk.

```sh
python3 measure.py --tool "$PWD/target/release/anton-chunk-study" \
  --inventory "$INVENTORY" --scratch "$SCRATCH" --output "$SCRATCH/trial.json"
```

The Linux study used system zstd 1.5.7. Each output archive was read back and verified before removal. [Runner](measure.py) · [Raw observations](results.json)
