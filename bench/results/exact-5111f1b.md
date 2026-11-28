# Shipping candidate 5111f1b on native APFS

Apple M4 Max MacBook Pro, macOS 27.2.1, Git 2.55.0. The release build used unmodified commit `5111f1b0cf1ce7b6245219dc96e85da793103b50`, with ordered ORIG_HEAD/branch updates and native Git unlock. [Build identity](checkout-macos-rc2/raw/identity.txt) · [Raw samples and harness](checkout-macos-rc2.md)

## Direct Git CLI

Six paired rounds per workload with all six orderings of stock Git, published RC1 and the shipping candidate. Each candidate had six verified seed hits and every checkout passed content, branch, ORIG_HEAD and dirty-edit checks. Wall times are milliseconds. The table reports medians, with create plus status calculated within each run.

| Workload | Stock / RC1 / 5111f1b create | Wins vs stock | Stock / 5111f1b create + first status | Stock / 5111f1b second status |
|---|---:|---:|---:|---:|
| 16 MiB, 128 files | 48.7 / 71.5 / 48.1 | 2/6 | 83.6 / 114.4 | 35.7 / 35.8 |
| Public T3 source, 6,001 files | 439.0 / 424.9 / 298.8 | 6/6 | 851.0 / 1,346.7 | 152.1 / 22.1 |
| 256 MiB, 512 files | 219.3 / 106.4 / 72.2 | 6/6 | 620.4 / 914.3 | 27.2 / 10.7 |

| Workload | Stock / 5111f1b create p95 | Stock / 5111f1b create CPU | 5111f1b empty-seed mean | Mean 5111f1b per create after 1 / 4 / 12 creates |
|---|---:|---:|---:|---:|
| 16 MiB, 128 files | 63.0 / 54.1 | 192.3 / 57.9 | 58.8 | 106.9 / 62.8 / 53.0 |
| Public T3 source, 6,001 files | 655.2 / 335.1 | 2,552.6 / 303.2 | 914.6 | 1,219.2 / 533.2 / 380.8 |
| 256 MiB, 512 files | 258.9 / 84.4 | 1,517.1 / 85.4 | 242.6 | 314.6 / 132.6 / 92.2 |

The candidate retained blank Git stat entries, so the first status read file contents. Create plus first status favored stock on all three fixtures. The measured mean foreground savings repaid one mean seed warm after 6 source creates and 2 asset creates. Small creates were close and sensitive to run order. CPU includes descendants, including parallel native Git checkout workers. Each six-sample p95 is the sample maximum. No system cache was purged.
An independent 18-round repeat on the small fixture gave 47.2 ms stock and 47.4 ms at 5111f1b. The candidate won 11/18 pairs. [Repeat samples](checkout-macos-rc2/raw/small-independent-repeat.json)


## Packaged T3

Nightly `0.1.14-nightly.20261127.5345` ran six fresh profiles per route and fixture, with all six route orderings. Each profile reused one authenticated WebSocket for settings, one cold create and three warm creates. Request time starts immediately before sending and ends on the matching reply. Warm values are medians of six within-profile medians. Times are milliseconds.

| Workload | Route | Cold RPC | Warm RPC | Warm first / second status | Verified hits |
|---|---|---:|---:|---:|---:|
| 16 MiB, 128 files | Stock | 187.4 | 163.9 | 38.3 / 37.7 | 0/18 |
| 16 MiB, 128 files | T3 built-in | 208.2 | 233.1 | 13.5 / 12.2 | 18/18 |
| 16 MiB, 128 files | 5111f1b | 223.8 | 234.8 | 38.4 / 38.3 | 18/18 |
| Public T3 source, 6,001 files | Stock | 1,049.5 | 1,016.1 | 223.2 / 49.3 | 0/18 |
| Public T3 source, 6,001 files | T3 built-in | 1,195.2 | 223.7 | 28.4 / 35.7 | 18/18 |
| Public T3 source, 6,001 files | 5111f1b | 1,081.5 | 1,755.5 | 30.6 / 32.6 | 18/18 |

Stock and Anton used the default T3 cache setting (off). Built-in cache hits were confirmed by sampled APFS clone IDs, Anton hits by the dispatch trace and sampled clone IDs. The packaged small fixture adds a tracked symlink to the 128 regular files. The corpus in both source experiments contains 114,354,961 tracked bytes.

T3 starts with an empty cache in each profile. The raw samples record the first cold response, subsequent statuses, and time until the cache is observed ready. Charging each route the full observed post-cold readiness interval gives these per-create averages over one cold and three warm requests, in stock / built-in / 5111f1b order. Small: 170.3 / 223.3 / 291.7 ms. Source: 918.4 / 544.3 / 2,001.3 ms. This conservative charge includes two status probes before the ready check.

## Integrity and reproduction

All 18 native Rust tests passed. Additional probes checked 1,102 blank index entries, preserved-mtime edits, mutated donor fallback, hook execution, a branch moving after registration and zero leaked registrations. Attached, detached, explicit lock/reason, busy branch and missing ref matched stock stdout, stderr, exit status, ORIG_HEAD and reflogs where applicable. Errors forced inside `getattrlistbulk` and combined `setattrlist` both produced a complete native fallback. [Test log](checkout-macos-rc2/raw/native-tests.log) · [Parity](checkout-macos-rc2/raw/parity.json) · [Integrity](checkout-macos-rc2/raw/integrity.json)

[Standalone runner](checkout-macos-rc2/harness/cli_bench.py) · [Persistent T3 runner](checkout-macos-rc2/harness/t3/exact_rpc.py) · [Full numerical summary](checkout-macos-rc2/raw/summary.json) · [Package and platform qualification](package-rc2.json)
