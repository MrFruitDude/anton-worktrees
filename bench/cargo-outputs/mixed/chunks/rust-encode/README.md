# Writing Anton archives without libzstd

A scratch build of the archive CLI replaced the C-backed Zstandard codec with `zstandard 0.1.9`. It kept the production gear chunking, level 12, exact-byte deduplication, raw fallback, donor selection and V3/V5 framing. The normal dependency tree contained no `zstd`, `zstd-safe` or `zstd-sys`. The adapter still uses the archive CLI's Unix filesystem integration.

| Directory input | Files | Released bytes | Rust bytes | Released wall / CPU | Rust wall / CPU |
|---|---:|---:|---:|---:|---:|
| Synthetic V3, one donor hop | 34 | 10,523 | 10,524 | 11.6 / 5.2 ms | 11.0 / 5.4 ms |
| Synthetic V5, two donor hops | 36 | 11,369 | 11,370 | 10.3 / 5.1 ms | 10.5 / 5.4 ms |
| Actual Cargo holdout, 23.24 MB | 20 | 6,431,559 | 6,435,306 | 5.02 / 4.97 s | 13.21 / 13.13 s |

Two warm Linux trials per arm ran in released, Rust, Rust, released order on one core. The Cargo Rust output was **0.06% larger** and used **2.64× the CPU**. Its index contained 103 stored raw blocks, 1,248 independent compressed frames, 641 one-hop donors and 864 two-hop donors. The synthetic inputs also included exact repeats and empty files. [Raw results](result.json)

The unchanged downloaded `anton-archive 0.1.0-alpha.2` verified both writers' archives and extracted all 90 input files from each writer. Each output matched its source byte count and SHA-256. The scratch reader also verified both writers' archives. Repeated capture produced identical archive hashes within each writer.

This qualifies Rust-only **directory capture** on these inputs. Both arms used the ordinary untrained directory mode. The experiment explicitly disables dictionary training and leaves indexed capture, broad corpus performance, malformed-input parity, FUSE and the Linux worker's SQLite dependency outside scope. The separate [decoder experiment](../rust-codec/README.md) verified reading an existing archive with a C-trained dictionary.

## Reproduce

Use Rust 1.96 or newer in a repository checkout containing commit `7cb4828`. Set `RELEASED` to the installed alpha.2 binary's absolute path. The Linux x86-64 archive package SHA-256 was `0da0c8bc8a04d8ffa276f552aa9e734b01c90eddcfe67fbd82ff7a758e96e94d`. These commands run the public V3 and V5 fixtures.

```sh
REPO=$(git rev-parse --show-toplevel)
cd "$REPO/bench/cargo-outputs/mixed/chunks/rust-encode"
SCRATCH=$(mktemp -d)
sh prepare.sh "$REPO" "$SCRATCH/source"
CARGO_TARGET_DIR="$SCRATCH/target" cargo build --release \
  --manifest-path "$SCRATCH/source/crates/anton-archive/Cargo.toml"
python3 -B run.py --released "$RELEASED" --rust "$SCRATCH/target/release/anton-archive" \
  --output "$SCRATCH/result.json"
```

An optional `--holdout ARCHIVE` selects libraries within 8 MiB and 16 MiB budgets from the first two trees in a local Cargo archive. The recorded run used the [decoder cache holdout](../check-cache/holdout-linux.json) and pinned a Linux CPU with `--cpu 5`.
