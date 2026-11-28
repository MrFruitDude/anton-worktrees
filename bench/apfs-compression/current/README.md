# T3 Mac checkout cache compression

On packaged T3 `0.1.14-nightly.20261128.5399`, direct tar reduced retained APFS allocation from **124.7 to 100.8 MB** and virtual-device reads from **147.8 to 75.1 MB**. Cache preparation CPU rose from **0.39 to 0.94 s**. Warm checkout and browser thread-open times showed no clear advantage. [Official nightly](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261128.5399)

![Six paired comparisons of allocation, reads, writes, cache CPU, warm checkout RPC and browser thread opens. Both compressed routes reduce disk I/O and use more preparation CPU.](comparison.png)

## Checkout-only measurements

Two reversed blocks on one Apple Silicon Mac. Each profile used a private APFS image and all 1,615 TypeScript files from the pinned public T3 server tree. The packaged server created one cold checkout and three warm checkouts. The experimental harness changed only materialization of the private cache. Native Git index and T3 cache validation and publication still ran. [Paired observations](mac-checkout.json)

| Median | Built-in cache | CPIO → ditto | Direct tar |
|---|---:|---:|---:|
| Retained APFS | 124.69 MB | 105.24 MB | 100.77 MB |
| Virtual-device reads | 147.78 MB | 83.94 MB | 75.14 MB |
| Virtual-device writes | 86.29 MB | 66.23 MB | 67.01 MB |
| Cache prep CPU | 0.385 s | 1.170 s | 0.943 s |
| Cache prep elapsed | 0.323 s | 1.070 s | 0.986 s |
| Cache ready after first response | 509 ms | 1,091 ms | 1,088 ms |
| Warm checkout RPC | 220 ms | 210 ms | 220 ms |
| Compressed TypeScript files per warm checkout | 0 | 403 | 1,615 |

Compared with built-in, direct tar reduced retained allocation by 19.2%, reads by 49.2%, and writes by 22.3%. It used 19.4% less preparation CPU than CPIO → ditto and retained 4.47 MB less. CPIO → ditto wrote fewer bytes in both blocks and read fewer bytes in one. Retained allocation includes source, Git data, cache and worktrees, minus the empty image. Before the server started, the image held about 46.1 MB above empty, primarily source and Git data. Device counters include checkout verification on the image and measure its virtual device. Cache-ready time runs from the first response to observed publication.

## Browser and correctness

A separate pair of reversed blocks measured normal Chromium thread navigation in the packaged app. Each profile opened four synthetic threads with 64 messages each and revisited them 24 times. Values below are medians of the two profile medians. First opens varied substantially, including built-in profile medians of 125 and 520 ms. [Paired browser observations](mac-ui.json)

| Thread open | Built-in cache | CPIO → ditto | Direct tar |
|---|---:|---:|---:|
| First visits | 323 ms | 144 ms | 151 ms |
| Warm revisits | 40.0 ms | 41.3 ms | 41.7 ms |
| Warm median, 48 pooled clicks | 39.20 ms | 40.80 ms | 42.95 ms |
| Warm p95, 48 pooled clicks | 51.5 ms | 50.5 ms | 51.1 ms |

The pooled p95 uses nearest rank. The clicks repeat within two profiles per arm. The browser suite repeated the disk measurements before opening Chromium. [Browser-suite measurements](mac-ui.json)

| Browser suite, median | Built-in cache | CPIO → ditto | Direct tar |
|---|---:|---:|---:|
| Retained APFS | 124.42 MB | 105.20 MB | 100.76 MB |
| Virtual-device reads | 151.79 MB | 99.31 MB | 65.63 MB |
| Virtual-device writes | 85.48 MB | 66.09 MB | 67.26 MB |

Across both `.5399` suites, all 48 checkouts passed independent full tracked-content checks, had clean Git status, and matched permissions against their cold Git control. These checks covered root and directory modes, regular files, the executable and the symlink. Both streams normalized the symlink to the native Git mode. All 36 warm checkouts matched the cache clone ID on the uncompressed control.

The post-timing probes verified 24 same-size edits with restored mtime across the two `.5399` suites. They checked the cache and untouched peers. The `.5399` checkout-only series and older `.5345` series checked the external fixture repository in that edit probe. The `.5399` browser series checked the mounted T3 source. Each suite independently verified the full content of every checkout.

These small samples support the storage and I/O result for this fixture. They leave latency differences, per-file compressed clone coverage, and behavior on repositories with filters or other checkout transformations open. Direct tar restored the archive symlink mtime, while CPIO → ditto recorded extraction time. The earlier corrected `.5345` run provides a cross-version check on retained allocation. Direct tar retained 100.77 MB against 124.42 MB for built-in. [Earlier corrected observations](older-nightly.json) · [Historical study and fixture preparation](../README.md)

To repeat the browser suite from the repository root, use the unpacked official T3 binary with its bundled dependencies and the pinned full TypeScript fixture.

```sh
python3 bench/apfs-compression/t3_compression.py \
  --t3 "$T3_BINARY" --fixture "$PUBLIC_FIXTURE" --output "$OUTPUT" \
  --compare-streams --measure-io --chromium "$CHROMIUM" --chromedriver "$CHROMEDRIVER"
```

Render the figure with `python3 chart.py` from this directory. Warm timings use a median within each profile and then across profiles. The JSON retains sample measurements and sharing counts with transient clone IDs removed.

A further six profiles measured ordinary reads on the same worktrees. Full scans after remount were faster, while warm reads and small slices were slower with direct compression. [Per-file read latency and CPU](reads.md)

A Rust alternative reused the compressed streams already present in Git’s pack. Its matched packaged T3 trial saved 8.4% of disk with lower read and write bytes and higher preparation CPU. [Rust cache experiment](../pack/t3/README.md)
