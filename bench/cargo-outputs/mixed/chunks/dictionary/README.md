# Trained dictionary for seekable Cargo artifact archives

This Linux lab extends the frozen sibling `chunked-cargo` archive. Every comparison packs the complete read-only 1,480-artifact inventory of 2,661,710,220 logical bytes. SHA-256 checks each input against the pinned inventory. Chunk recipes keep the original bytewise comparison after hash lookup, and all raw or compressed chunks remain independently readable.

The dictionary trains from at most 24 evenly spaced 1 KiB samples per distinct file checksum, capped at 512 source files. A second bytewise check removes duplicate sample content. The corpus supplied 7,016 distinct samples (7,184,384 bytes). The same 112 KiB dictionary is trained independently in each dictionary arm and stored as an archive prefix. The new 24-byte trailer locates the dictionary and index. The no-dictionary arms have the same trailer layout. Training, dictionary bytes, archive metadata, file flush and publication are charged to the result.

Verification reconstitutes and SHA-256 checks every artifact in memory. Each arm checks 1,024 random ranges of up to 4 KiB against its source. The warm archive and native samples are primed using the same offsets. The archive-only advised-cold samples discard the touched archive pages with `POSIX_FADV_DONTNEED` immediately before timed reads. This is an advisory page-cache control. It makes no assertion about the filesystem or device's cache state. The archive index and loaded dictionary deliberately remain resident for random-read measurements. Archive open includes a separate whole-file advisory discard before timing. No benchmark drops system-wide caches or modifies source files.

## Results

| Gear target | Zstd | Dictionary | Archive MB | Pack wall / CPU s | Open ms | Full decode s | Warm p50 / p95 µs | Advised-cold p50 / p95 µs |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 KiB | 3 | none | 124.14 | 29.91 / 28.96 | 8.90 | 14.40 | 42.6 / 85.6 | 41.9 / 255.1 |
| 16 KiB | 3 | 112 KiB | 122.53 | 31.33 / 30.90 | 6.91 | 16.99 | 47.0 / 100.8 | 48.9 / 299.7 |
| 4 KiB | 3 | none | 119.61 | 29.53 / 29.16 | 19.70 | 16.72 | 19.3 / 37.5 | 23.1 / 273.1 |
| 4 KiB | 3 | 112 KiB | 120.68 | 32.37 / 30.44 | 334.17 | 18.05 | 17.2 / 35.3 | 19.1 / 1840.3 |
| 8 KiB | 12 | 112 KiB | 109.41 | 70.05 / 59.34 | 11.48 | 14.99 | 27.4 / 54.9 | 26.3 / 61.3 |
| 16 KiB | 12 | 112 KiB | 112.29 | 61.49 / 58.20 | 908.79 | 15.93 | 45.0 / 92.4 | 44.5 / 104.6 |
| 16 KiB | 12 | none | 115.68 | 52.20 / 51.60 | 6.26 | 14.17 | 43.4 / 86.2 | 45.6 / 325.8 |
| 4 KiB | 12 | 112 KiB | 109.04 | 54.58 / 54.15 | 1458.17 | 41.10 | 19.7 / 51.5 | 236.7 / 2875.1 |

The smallest verified archive was **109.04 MB**, 12.2% below the same-format 16 KiB level-3 baseline and **8.18×** smaller than the measured 891.90 MB of retained compressed Btrfs. The lab did not reach 89.19 MB. At the same 16 KiB target, the dictionary saved 1.30% at level 3 and 2.93% at level 12. It enlarged the 4 KiB level-3 archive by 0.89%. Training took 0.68–0.79 s per dictionary arm.

Runs were sequential on an Intel Core i5-8400 host with ext4 scratch and system Zstd 1.5.7. These are single runs per setting and the advised-cold tail was variable.

## Reproduction

Build the release executable in this directory with `cargo build --release --locked`. Run the sweep with the [mixed study inventory](../../inventory.py) and a disposable directory on your data disk.

```sh
python3 measure.py --tool "$PWD/target/release/anton-chunk-study" \
  --inventory "$INVENTORY" --scratch "$SCRATCH" --output "$SCRATCH/trial.json"
```

The Linux study used system zstd 1.5.7. Each output archive was read back and verified before removal. [Runner](measure.py) · [Raw observations](results.json)
