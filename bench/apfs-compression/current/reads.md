# Reading the compressed T3 worktrees

Across two reversed blocks on the same Mac mini, streaming all 1,615 TypeScript files from an APFS volume just remounted took 308 ms with the built-in cache and 255 ms with the direct compressed cache. Direct compression cut device reads for that pass from 37.3 to 12.8 MB. Reading 64 small slices took longer, and full-file reads from a warm cache also took longer.

| Ordinary reads from the first warm T3 checkout | Built-in | CPIO to ditto | Direct tar |
| --- | ---: | ---: | ---: |
| 64 slices after remount, elapsed | 18.4 ms | 19.7 ms | 22.1 ms |
| 64 slices, warm elapsed | 2.0 ms | 2.1 ms | 2.4 ms |
| Warm single slice, 95th percentile | 39 µs | 45 µs | 47 µs |
| All files after remount, elapsed | 307.6 ms | 197.4 ms | 255.1 ms |
| All files after remount, reader CPU | 91.7 ms | 119.4 ms | 184.9 ms |
| All files after remount, virtual-device reads | 37.33 MB | 18.18 MB | 12.78 MB |
| All files, warm elapsed | 54.8 ms | 56.1 ms | 62.7 ms |

Each arm used a new private APFS image, the same packaged T3 nightly and four ordinary checkout RPCs. All 24 checkouts passed content and permission comparisons. Each of the 18 warm checkouts shared the sampled control file with the cache. Both arms with native compression kept the files directly readable. Each cold and warm edit probe restored mtime and verified source, peer and cache isolation.

The partial workload opened each of 64 distinct paths once and read up to 4 KiB near the middle using `pread`, totaling 210,794 bytes. The full pass read 32,316,596 bytes across all 1,615 files. Each workload began with a new image remount, followed by four warm passes. Hashes matched the independently prepared source on every pass. Elapsed times include hashing. The per-slice timing covers open, read and close only. Medians pool two first passes or eight warm passes per arm. The warm single-slice percentile uses 512 observations per arm. Host file caching can survive a remount. Device counters include filesystem and sampling overhead.

Run the same checkout harness with `--file-reads --compare-streams --measure-io`. [Ordinary read calls](../file_reads.py) · [Per-pass and per-slice observations](ordinary-reads.json) · [Cache creation and browser measurements](README.md)
