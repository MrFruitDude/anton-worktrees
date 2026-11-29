# Harvest a dependency after an ordinary Cargo build

A normal build in A was enough to prepare a private reflink seed for B on
Cargo 1.100.1 and Linux Btrfs. B reused `memchr 2.8.3` and compiled its own
`leaf` and `app`. In two reversed-order pairs, harvest had the lowest total
for both worktrees. Warm sccache was slightly faster for B when the full
harvest and validation cost was charged to B.

| Pair | Arm | A build | Harvest | B build | Total |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Stock | 502.60 ms | | 513.14 ms | 1,015.74 ms |
| 1 | sccache | 920.78 ms | | 184.95 ms | 1,105.73 ms |
| 1 | Harvest | 510.30 ms | 92.49 ms | 117.11 ms | 719.90 ms |
| 2 | Harvest | 557.38 ms | 92.56 ms | 117.89 ms | 767.83 ms |
| 2 | sccache | 734.22 ms | | 188.48 ms | 922.70 ms |
| 2 | Stock | 456.01 ms | | 461.96 ms | 917.97 ms |

The harvest timer includes identifying and validating the unit, preparing
its private directories, reflinking it, and verifying timestamps, hashes
and distinct inodes. The sccache arms used the checksum-verified Mozilla
0.20.1 x86_64 musl release with default options and an isolated local disk
cache. Each second build added one Rust cache hit and zero misses. As in
the original control, daemon startup was outside the timer.

## What crossed worktrees

The runner identified the exact crates.io package ID, library target and
filenames from Cargo's `compiler-artifact` output. It copied four files with
their native names and layout using `cp -a --reflink=always`.

- The emitted `.rlib` and `.rmeta` in the matching unit's `out` directory.
- `dep-lib-memchr` and `lib-memchr` in its native fingerprint directory.

One-file omissions confirmed each of these four is needed for freshness on
this fixture. Omitting the depfile, invocation timestamp or JSON fingerprint
from the wider initial copy left the dependency fresh. The final runs
copied none of those files. The tool copied no executables, app units or leaf units,
and changed no Cargo metadata bytes. An independent concurrent build of
opposite edits produced `12 1` and `13 1`. Cleaning A left B runnable and its
build remained entirely fresh.

## Integrity boundary

In a separate disposable run, corrupting the source library header changed
its SHA-256 and mtime. The harvest faithfully replicated the changed bytes.
Cargo still declared `memchr` fresh. Rust then reported E0786 and no app was
produced. A successful ordinary build, Cargo freshness and matching
post-copy digests are insufficient to trust a mutable producer. Publishing
a reusable seed requires a trusted, sealed build identity and an artifact
digest verified against that sealed build before consumption.

[Matched raw observations](results.json) · [Summary](summary.json) ·
[Omission evidence](ablation.json) · [Runner](run.py)

To reproduce, set `CARGO` to the standalone Cargo 1.100.1 binary and
`REGISTRY_HOME` to the Cargo home containing the offline memchr archive.

```sh
python3 -B run.py --cargo "$CARGO" --registry "$REGISTRY_HOME" --sccache ../sccache/sccache-v0.20.1-x86_64-unknown-linux-musl/sccache --output results-new.json
```
