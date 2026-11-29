# Source sharing in T3’s native APFS cache

Packaged T3 nightly `.5413` on one arm64 MacBook Pro with macOS 27.2.1. Each arm used a fresh ownership-enabled APFS container, an isolated T3 profile, and the same 6,001-file public source snapshot. The matched control used T3's normal Git-populated cache. The candidate called Anton's strict source-sharing helper immediately after Git populated the private staging tree and before T3 published it. The T3 executable and the Homebrew Git executable were unmodified. Both arms used the same wrapper to identify and time the private Git call. [Runner](run.py) · [Wrapper](git_shim.rs)

The wrapper checks the tree ID, staging path, sibling index path, and staging state before it invokes the helper. The helper in the measured Homebrew build at `007c26d326f29d55e87f985d3fbfda2f28a63e32` is byte-identical to the production helper at `849fa7afe031ddba6e95058d78f63ffec2a63784`. The two revisions differ only in `apfs_donor_tests.rs`. The donor source SHA-256 was `f6ba3cabe21e1ce1fd6e7076b6c5d9c4945a54ecf4bdccfab69761bb104e40c7`. The wrapper binary SHA-256 is recorded with each run.

## Method

- Each arm made one cold create and three warm `vcs.createWorktree` RPCs. It checked branch, HEAD, clean status, tracked index rows, mode and file content against the source. APFS clone IDs establish which data each checkout shared.
- The first published cache entry determines readiness, reported as milliseconds after the cold RPC returned. The harness checks the cold checkout's first status before checking for publication and polls at 20 ms thereafter. Timings include the local RPC client.
- Volume growth is APFS container usage above the settled pre-request baseline. Usage was sampled after sync, detach and reattach, before any edit probes. Cache private payload is the sum of APFS private stream sizes for tracked files.
- The ordinary edit probe changes one byte, checks Git detection and peer bytes, then restores the checkout. A fresh warm checkout also gets a same-size edit with its original mtime restored at nanosecond precision. The same probe runs on a separate ordinary Git worktree. All use default Git stat behavior.

## Homebrew results

Both orders used Git 2.55.0, Python 3.14.8 and Node 25.2.1. All 3,343 size-eligible files carried `com.apple.provenance` in source and cache. The candidate shared all 3,343 with the source in both orders. Every warm checkout in both arms shared all 6,001 files with its cache. [Control first](homebrew-forward.json) · [Candidate first](homebrew-reverse.json)

| Metric | Control first, control / candidate | Candidate first, control / candidate |
| --- | ---: | ---: |
| APFS growth above baseline | 273.0 / 156.0 MB | 273.0 / 157.0 MB |
| Private cache payload | 127.7 / 10.9 MB | 127.7 / 10.9 MB |
| Readiness after cold RPC | 2,070 / 5,139 ms | 4,797 / 7,850 ms |
| Median warm RPC, three observations per arm | 1,835 / 1,364 ms | 4,022 / 1,063 ms |

The candidate saved 116–117 MB of volume growth and added about 3.1 s before cache readiness. Warm RPC timings varied widely across the two orders. Both arms detected the ordinary edits, left peers unchanged, and restored clean status. All four warm cache probes and four ordinary Git controls detected the same-size edit with the mtime restored. The candidate ordinary edit targeted a verified source-shared path.

This qualifies the staging seam for the measured fixture and launch chain. The prototype depends on an internal T3 command and path layout.

A follow-up limited sharing to the 230 files of at least 64 KiB. It saved about 61 MB in each trial order and lowered staging CPU. A same-size edit with its timestamp restored went undetected once. [Matched T3 trials, CPU and virtual-device I/O](large-files/README.md)

## Apple Git preflight

The Apple launcher used Apple Git 2.54.0. Path-level inspection found no xattrs on all 3,343 size-eligible source files and `com.apple.provenance` on all 3,343 corresponding cache files. Source/cache clone IDs matched for zero files in both arms. Warm worktrees still matched the cache for all 6,001 files. The Apple and Homebrew launch chains produced different source metadata on this host. [Apple launcher preflight](apple-launcher-preflight.json)

## Reproduce

Run on Apple Silicon with Homebrew Git, Python and Node. The runner verifies the packaged T3 binary, T3 archive, pinned Git tree, file bytes and modes. Supply empty disposable build and scratch directories. Use the public fixture builder to produce the Git directory named `source.bundle`, then pass that directory as `--fixture`. If you have the original bundle file as well, `--bundle` checks its SHA-256. [Fixture builder](../results/checkout-macos-rc2/harness/build_t3_fixture.py)

```sh
cp bench/apfs-native-source-sharing/Cargo.{toml,lock} "$probe_build/"
mkdir -p "$probe_build/src"
cp bench/apfs-native-source-sharing/git_shim.rs "$probe_build/src/main.rs"
git -C "$anton" show 849fa7a:src/seed/apfs_donor.rs > "$probe_build/src/apfs_donor.rs"
cargo build --locked --release --manifest-path "$probe_build/Cargo.toml"

PYTHONPATH=bench /opt/homebrew/bin/python3 -B bench/apfs-native-source-sharing/run.py \
  --t3 "$t3_binary" --archive "$t3_archive" \
  --fixture "$fixture_clone" --shim "$probe_build/target/release/t3-native-source-sharing-probe" \
  --scratch "$scratch" --output "$results" --git /opt/homebrew/bin/git \
  --node /opt/homebrew/bin/node --donor-commit 849fa7afe031ddba6e95058d78f63ffec2a63784
```

Add `--reverse` for candidate-first order.
