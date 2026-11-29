# Decoded block reuse during archive verification

A research-only 24 MiB cache lowered median `anton-archive check` wall time from **7.904 s to 6.128 s** and CPU time from **7.821 s to 6.071 s** on the 1,480-file Cargo corpus. All four warm, alternating-order process pairs improved. A same-toolchain control confirmed the result. The candidate lives in an isolated patch against `bef5409`.

| Warm observation | Baseline | 24 MiB cache |
| --- | ---: | ---: |
| Main corpus median wall time, exact released Linux CLI | 7.904 s | 6.128 s |
| Main corpus median CPU time, exact released Linux CLI | 7.821 s | 6.071 s |
| Main corpus process read bytes | 524,268,748 | 219,399,954 |
| Main corpus process read calls | 254,906 | 125,839 |
| Main corpus median wall time, same-toolchain control | 7.973 s | 6.211 s |
| Independent 27-file Cargo holdout median wall time | 0.423 s | 0.344 s |
| Disjoint 128 MiB control median wall time, same toolchain | 0.590 s | 0.586 s |

The released CLI verified 415 distinct recipes. Reading their block graph predicts 254,458 decode requests for 50,617 distinct blocks, including recursive dictionary donors. The candidate counts expected reuse and keeps high-demand decoded blocks within a 24 MiB retained budget, including its block lookup table. Its planner also needs temporary counting and sorting space. The disjoint workload selected no blocks to retain and both controls made 16,511 process read calls. The main timed arms had zero device reads under the warm test. Process read bytes count bytes returned by read calls, including page-cache hits.

Two cap-screening pairs gave 7.067 s wall and 6.774 CPU s at 8 MiB versus 6.207 s wall and 6.084 CPU s at 24 MiB. Against the released median from the separate primary pairs, 8 MiB retained about half of the wall-time savings and 60% of the CPU savings. The separate holdout contained 27 Cargo `.rlib` files totaling 58,797,424 bytes, none matching the primary inventory by content hash. The disjoint control consisted of 32 synthetic files and 16,384 independently referenced uncompressed blocks.

| Native peak RSS | Released | 8 MiB cache | 24 MiB cache |
| --- | ---: | ---: | ---: |
| Main corpus | 5,688–5,736 KiB | 13,744–13,808 KiB | 30,480–30,532 KiB |
| Cargo holdout | 3,436–3,468 KiB | 11,716–11,756 KiB | 14,888–14,892 KiB |
| Disjoint control | 3,308–3,388 KiB | 3,436–3,484 KiB | 3,500–3,556 KiB |

The cache is private to one check of an immutable archive. Both binaries rejected body corruption in a shared donor and an independent, single-use block. Their success output matched exactly, and both extracted the same verified 26,502,690-byte Cargo artifact. Extraction uses the original decode path. The prior [FUSE cache study](../decoder-cache/README.md) measured mounted reads with a different cache and access pattern.

## Reproduce

Apply [the candidate patch](cache-24.patch) to a private copy of `bef5409` and build with locked release dependencies. Change `CACHE_BUDGET` to `8 << 20` in a separate build for the smaller cap. The primary archive SHA-256 is `07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853`. The baseline binary is from the released Linux x86-64 package with archive SHA-256 `4d1ed714915cce9d577288e6616e2fab0fc8962933ebf803f3f885ecefa0f718`. The same-toolchain baseline is an unmodified release build from the same commit. Local builds used Rust 1.99.1.

Run [measure.py](measure.py) with the two baselines, both cache builds, both archives, an allowed Linux CPU and a private scratch directory. This uses process CPU and `/proc/PID/io` plus four balanced pairs for the primary, holdout and disjoint trials. For RSS, compile [wait-rss.c](wait-rss.c) and supply it to [memory.py](memory.py). Its small native launcher keeps Linux `wait4` accounting from inheriting the larger Python parent's memory floor.

[Timing, I/O and correctness results](result-linux.json) · [RSS results](memory-linux.json) · [Holdout capture](holdout-linux.json)
