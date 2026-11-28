# Reusing Git pack streams in T3's Mac cache

On the official Apple Silicon T3 `.5399` build, the Rust inline and resource-fork hybrid reduced retained APFS allocation from **125.16 to 114.71 MB** and virtual-device reads from **157.81 to 107.14 MB**. Cache preparation CPU rose from **0.329 to 0.456 s**. [Official nightly](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261128.5399)

![Native T3 and Rust cache variants compared for allocation, device I/O, CPU, availability and warm checkout](comparison.png)

Two reversed triples used one MacBook Pro, macOS 27.2.1, private APFS images and the pinned 1,615-file public TypeScript fixture. Each profile made one cold and three warm checkouts. The Rust stage read the actual pack and index of the mounted T3 source clone. Timed work included index creation, pack checksums, entry and stream verification, compressed-file installation and readback, and native Git checkout for the excluded subset. T3 continued to validate and publish its cache. [Paired observations](comparison.json)

| Median | Built-in | Rust inline | Rust inline + resource fork |
|---|---:|---:|---:|
| Retained APFS | 125.16 MB | 122.33 MB | 114.71 MB |
| Virtual-device reads | 157.81 MB | 139.32 MB | 107.14 MB |
| Virtual-device writes | 88.80 MB | 84.98 MB | 76.91 MB |
| Virtual-device reads across warm checkouts | 111.47 MB | 92.98 MB | 69.83 MB |
| Cache preparation CPU | 0.329 s | 0.392 s | 0.456 s |
| Cache preparation elapsed | 0.237 s | 0.371 s | 0.459 s |
| Cache ready after first response | 286 ms | 389 ms | 454 ms |
| Cold checkout RPC | 491 ms | 462 ms | 498 ms |
| Warm checkout RPC | 161 ms | 170 ms | 183 ms |
| Second warm Git status | 15.8 ms | 17.7 ms | 16.4 ms |
| Compressed TypeScript files per warm checkout | 0 | 1,033 | 1,385 |

Retained allocation excludes the empty image. The virtual-device counters include checkout verification. Warm latencies take each profile's median, then the median across the two profiles. The resource-fork arm saved 10.45 MB retained and 50.67 MB of reads against built-in. Both Rust arms added preparation CPU and elapsed time in both blocks. The resource-fork arm also had higher warm RPC medians in both blocks. The trial size limits conclusions about latency.

The inline arm reused 1,033 streams, covering 5,224,334 logical bytes. The resource-fork arm added 352 streams and covered 15,602,795 logical bytes in total. The combined arm sent 232 paths to native Git, including 145 deltas, 84 files larger than one chunk, one unprofitable file and the two controls. Git handled the fixture executable too. Eligible objects were validated with the indexed CRC, full zlib stream consumption and Git SHA-1. Transparent readback matched the independently decoded content by SHA-256. [Git pack format](https://git-scm.com/docs/gitformat-pack) · [Git checkout-index](https://git-scm.com/docs/git-checkout-index)

All 24 checkouts passed full content, permission and clean-status checks. The uncompressed control proved all 18 warm clone hits. After the measurements, Git detected same-size, restored-mtime edits to actual type-3 and type-4 warm files. The mounted source, published cache and untouched peers kept their bytes.

## Earlier inline runs

Two earlier, separate reversed pairs on the same MacBook measured Python and the first Rust port against their own built-in controls. Python used 0.430 s median preparation CPU against 0.344 s native. The first Rust port used 0.399 s against 0.329 s native. In the final triple, optimized inline still added about 0.063 s. The separate runs leave the effects of language and run conditions unresolved. [Earlier paired CPU and elapsed observations](prior-inline.json)

## Reproduce

Use a disposable checkout, Homebrew Git and Python, Rust, the unpacked official T3 arm64 release with its bundled dependencies, and the full TypeScript fixture. The [parent instructions](../../README.md) cover fixture preparation.

```sh
proof=bench/apfs-compression/pack/t3
git apply "$proof/harness.patch"
rustc --edition 2021 -O "$proof/materialize.rs" -o bench/apfs-compression/pack-materializer
python3 bench/apfs-compression/t3_compression.py \
  --fixture "$PUBLIC_FIXTURE" --t3 "$T3_BINARY" --output "$OUTPUT" --measure-io
```

This experiment uses private APFS encodings in a pinned T3 cache stage. The resource fork supports one complete Git zlib stream of at most 64 KiB of logical data. Larger files and deltas go through Git. General repositories may need checkout filters or other transformations that this experiment does not cover.
