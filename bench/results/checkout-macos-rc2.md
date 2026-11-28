# RC2 checkout qualification on native APFS

This record accompanies the exact candidate report in [exact-5111f1b.md](exact-5111f1b.md). It pins the build, raw samples, harness and limits for release `v0.2.0-rc.2`.

## Build and machine

- Candidate commit: `5111f1b0cf1ce7b6245219dc96e85da793103b50`
- Candidate executable SHA-256: `2bb41f41ea7b750f68f792337ccc27a10746db7a7f34a528048fda69317d5b98`
- Locally exported source archive SHA-256: `4f8247d08de056af941e3dbf2cc54ef7ec21ccf20d8d6c5412e1d2643e2fc43a`
- Machine: Apple M4 Max MacBook Pro, macOS 27.2.1 (26B131), arm64, APFS
- Git: 2.55.0; Rust: `rustc 1.99.0 (b940084d7 2026-09-28)`
- Packaged T3: `0.1.14-nightly.20261127.5345`, arm64 macOS build SHA-256 `eff9499d525851a752da4cae75ddea507166ddc93c01b4536f6151a6d40851dd`
- Exact persistent RPC client SHA-256: `7d83fbc5e2f27974697e88daf0cb46d18b1b9fcc5ef0eb9c904ba164e0455bb1`
- Source: [identity](checkout-macos-rc2/raw/identity.txt), [provenance](checkout-macos-rc2/raw/provenance.txt), [package asset verification](package-rc2.json)

The candidate was built from a Git archive of the pinned commit with `cargo test --release --locked --offline`; the resulting native executable was used without source changes. All 18 native Rust tests passed. Additional parity and integrity records are included in the raw folder.

## Six packaged T3 comparisons

The two fixtures each compare stock T3, T3 built-in cache and the RC2 Git adapter. Each route ran in six counterbalanced blocks, one fresh T3 profile per route/block, with one authenticated persistent WebSocket per profile, one cold create and three warm creates. Each candidate and built-in trial verified 18 of 18 seed/cache hits. Stock verified zero. Values below are medians in milliseconds; the warm RPC value is the median of six within-profile medians. The `charged` column includes the complete observed readiness delay after the cold response, amortized across four creates.

| Fixture | Route | Cold create RPC | Warm create RPC | Warm first / second status | Charged per create | Hits |
|---|---|---:|---:|---:|---:|---:|
| Small, 128 files / 16 MiB | Stock | 187.4 | 163.9 | 38.3 / 37.7 | 170.3 | 0/18 |
| Small, 128 files / 16 MiB | T3 built-in | 208.2 | 233.1 | 13.5 / 12.2 | 223.3 | 18/18 |
| Small, 128 files / 16 MiB | RC2 adapter | 223.8 | 234.8 | 38.4 / 38.3 | 291.7 | 18/18 |
| Public T3 source, 6,001 files | Stock | 1,049.5 | 1,016.1 | 223.2 / 49.3 | 918.4 | 0/18 |
| Public T3 source, 6,001 files | T3 built-in | 1,195.2 | 223.7 | 28.4 / 35.7 | 544.3 | 18/18 |
| Public T3 source, 6,001 files | RC2 adapter | 1,081.5 | 1,755.5 | 30.6 / 32.6 | 2,001.3 | 18/18 |

The small fixture adds a tracked symlink to 128 regular files. The public source fixture contains 114,354,961 tracked bytes. Stock and RC2 used T3's default cache setting, off. The RPC raw files include all individual blocks, profiles, timing samples, checksums and hit evidence: [small](checkout-macos-rc2/raw/rpc-small.json) and [source](checkout-macos-rc2/raw/rpc-source.json). The numerical rollup is [summary.json](checkout-macos-rc2/raw/summary.json).

This comparison does not show a packaged T3 latency improvement for RC2. For the source fixture, RC2 warm create RPCs were slower than stock and the built-in cache. These data should not be described as a no-regression result. The cold create plus first status cost also exceeded stock in the standalone CLI comparisons for all three fixtures. See [exact CLI and T3 analysis](exact-5111f1b.md).

## Direct CLI comparison

Six paired rounds were run for each fixture with all six stock / RC1 / RC2 orderings. Fixtures were 16 MiB (128 files), the 6,001-file public T3 source tree, and 256 MiB (512 files). Each candidate checkout passed content, branch, `ORIG_HEAD` and dirty-edit checks. Raw, individual samples are retained as [small](checkout-macos-rc2/raw/cli-5111f1b-small.json), [source](checkout-macos-rc2/raw/cli-5111f1b-source.json) and [assets](checkout-macos-rc2/raw/cli-5111f1b-assets.json).

The exact summary reports median create times for RC2 of 48.1 ms (small), 298.8 ms (source), and 72.2 ms (assets), versus stock at 48.7, 439.0 and 219.3 ms. Create plus first status was slower than stock on all three: 114.4 vs 83.6 ms, 1,346.7 vs 851.0 ms, and 914.3 vs 620.4 ms. The candidate retains blank Git stat entries, so first status reads file content. Six-sample p95 is the sample maximum. No system cache was purged. CPU includes descendant Git checkout workers.

## Reproduction files

- [Standalone CLI runner](checkout-macos-rc2/harness/cli_bench.py)
- [Persistent packaged T3 runner](checkout-macos-rc2/harness/t3/exact_rpc.py) and its local Python/WebSocket helpers in the same directory
- [Raw candidate and fixture identity](checkout-macos-rc2/raw/identity.txt)
- [Native test log](checkout-macos-rc2/raw/native-tests.log)
- [Parity checks](checkout-macos-rc2/raw/parity.json)
- [Integrity checks](checkout-macos-rc2/raw/integrity.json)

The fixture builder fetches the pinned public T3 revision and creates both inputs. It reproduced the exact benchmark Git tree `b9fd7825cf27b09c946322d8f54d52884813154b`, with 6,001 files and 114,354,961 bytes. Tar metadata differs from the original archive. [Fixture builder](checkout-macos-rc2/harness/build_t3_fixture.py)

```sh
python3 bench/results/checkout-macos-rc2/harness/build_t3_fixture.py /path/to/fixture-root
mkdir -p /path/to/fixture-root/exact-results
```

## Package coverage

RC2 provides six native release targets: macOS arm64 and x86-64, Linux glibc arm64 and x86-64, and static Linux musl arm64 and x86-64. The packaged arm64 macOS and x86-64 musl binaries passed downloaded-binary install/scheduler smoke checks. Linux x86-64 glibc has a required baseline through glibc 2.34 and references optional symbols at 2.39. Linux ARM64 glibc requires 2.39. Both musl executables are static. Debian 11.11 with glibc 2.31 ran the x86-64 musl build. See [package-rc2.json](package-rc2.json) for all six archive and executable digests, aliases and smoke details.

### Commands

The saved runner files are self-contained apart from the pinned programs and source fixture. On the original APFS machine, with `t3-source.tgz`, the RC1 executable at `release/strata-worktrees`, and the RC2 executable supplied as `candidate`, the standalone source comparison uses the following commands.

```sh
python3 bench/results/checkout-macos-rc2/harness/cli_bench.py /path/to/fixture-root bench source \
  --rounds 6 --second-status --candidate /path/to/rc2/strata-worktrees \
  --rc1 /path/to/rc1/strata-worktrees --out rc2-source.json
```

For the persistent packaged T3 source blocks, place the prepared fixture repository at `/path/to/fixture-root/source.bundle`, then run:

```sh
PYTHONPATH=bench/results/checkout-macos-rc2/harness/t3 \
  python3 bench/results/checkout-macos-rc2/harness/t3/exact_rpc.py \
  /path/to/fixture-root /path/to/t3 /path/to/rc2/strata-worktrees source
```

The small T3 blocks use the same command with `small`. The source workload expects a repository at `source.bundle`; the harness creates isolated profiles and saves `rpc-source.json` under `exact-results/`. These commands describe reproduction, not a fresh run performed while preparing this documentation.
