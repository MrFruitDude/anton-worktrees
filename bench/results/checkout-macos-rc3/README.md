# Packaged T3 checkout with Anton RC3 on APFS

T3's built-in cache had the fastest repeated creates in both blocks. Its median was **282 ms** across six confirmed hits, versus **1,630 ms** for Anton RC3 and **989 ms** for repeated stock creates. Anton RC3 and built-in T3 both produced full-file APFS cache hits on every repeat.

The holdout used the same 6,001 regular files and 114,354,961 logical bytes in every profile. Six profiles ran in two reversed blocks on one Apple Silicon MacBook. Each made one cold request and three exact repeats using different branch names. Stock used T3's default cache-off setting. The built-in arm enabled T3's cache in its private profile and read that setting back. The RC3 arm kept T3's cache off and used the downloaded Anton executable as Git's private PATH shim. [Runner](run.py) · [Raw observations](raw.json)

The timers cover the normal authenticated `vcs.createWorktree` RPC, including the Node client launch and connection, and the first external `git status` directly after the response. The built-in cache prepared automatically. The RC3 arm invoked its normal `warm` command after the first response and status. Cache readiness was measured separately. No settings or profiles left the disposable workspace.

![Warm checkout latency and retained file data](comparison.png)

After four worktrees, the source, four checkouts and cache together used 638.34 MB of distinct regular-file data with stock T3, 383.76 MB with the built-in cache and 383.75 MB with RC3. The measured difference between the two caches was 16,384 bytes. Both reversed blocks agreed. This counts APFS clone groups across the tracked paths and cache files. A whole-volume allocation would also include filesystem and Git metadata. [Chart source](chart.py)

## Results

| Profile block | Route | Cold RPC ms | Median repeat RPC ms | First cold status ms | Median first repeat status ms | Cache ready after cold response ms |
|---|---|---:|---:|---:|---:|---:|
| 1 | Stock | 1,101.8 | 1,114.5 | 26.9 | 27.2 | n/a |
| 1 | Built-in | 958.7 | 269.2 | 275.8 | 25.1 | 276.2 |
| 1 | Anton RC3 | 1,093.2 | 1,564.0 | 25.7 | 25.1 | 1,081.6 |
| 2 | Anton RC3 | 1,129.4 | 1,675.6 | 26.3 | 27.5 | 1,046.1 |
| 2 | Built-in | 567.8 | 285.6 | 41.9 | 26.9 | 422.3 |
| 2 | Stock | 678.0 | 864.1 | 164.1 | 52.5 | n/a |

All 24 checkouts passed branch, HEAD, clean-status and full tracked manifest checks. Each of the six warm requests in each cache arm matched its payload's APFS clone ID on all 6,001 files. Anton reported one seed hit per warm request. Stock generated no cache entries. For the sampled warm mtimes, built-in matched the cache payload on 48/48 samples and Anton matched it on 0/48. Neither arm matched source-file mtimes in those samples.

One MacBook ran macOS 27.2.1, Git 2.55.0 and Node 25.2.1. The one-minute host load samples ranged from 7.6 to 16.8 on 14 logical CPUs. Each arm had two cold samples and six repeats nested in two profiles. The figures describe this fixture on this machine. Cold timings varied substantially, and the sample is too small for a stable tail-latency estimate.

A separate capacity run retained 40 worktrees per route. It measured all allocated space after remount, including Git and filesystem metadata. [Whole-volume comparison](forty/README.md)

## Exact inputs

| Input | Commit or SHA-256 |
|---|---|
| T3 `v0.1.14-nightly.20261128.5399` commit | `c48413adf9ccba9aace252012155bdc8e99b9e5a` |
| T3 arm64 archive SHA-256 | `a57423b6c711648fa0abb3f2defd599e403d8e64e4c97e0143d07b4e910a333c` |
| T3 executable SHA-256 | `c0a7f5fa268a350a65d36f3cba97ed61172cc99181db3ead77aae4c03c958cf8` |
| Anton `v0.2.0-rc.3` commit | `fcdc3b4bad3c1e19dba365cf57b0c9ef2d58df7e` |
| Anton arm64 archive SHA-256 | `78cbf281f33e09ba388c9adfcaf7e5bd098bf9681b6f19a8b676173b8a080e24` |
| Anton executable SHA-256 | `1805918c8ddfb1c59bb1ed1e228c82eceb47b4242e1d60f66a5bfbe605472110` |
| Original fixture bundle SHA-256 | `a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8` |
| Materialized fixture Git tree | `b9fd7825cf27b09c946322d8f54d52884813154b` |
| Mode and byte manifest SHA-256 | `07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863` |

The T3 archive matched the official release's SHA256SUMS and GitHub digest. The Anton archive matched both its published checksum sidecar and GitHub digest. The unpacked binaries reported the named versions. [T3 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261128.5399) · [Anton release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.3)

## Reproduce

Run in a disposable APFS directory on Apple Silicon with Homebrew Node, Git and Python. Supply the two downloaded release archives, their extracted binaries and the original fixture checked out on `main`. The public fixture builder regenerates the exact tree and tracked manifest with its own commit and bundle bytes. When using that builder, omit `--fixture-bundle`. [Fixture builder](../checkout-macos-rc2/harness/build_t3_fixture.py) · [Shared T3 harness](../../t3_builtin_cache.py)

```sh
python3 bench/results/checkout-macos-rc3/run.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" \
  --anton "$ANTON_BINARY" --anton-archive "$ANTON_ARCHIVE" \
  --fixture "$FIXTURE_REPO" --scratch "$PRIVATE_APFS_SCRATCH" \
  --node /opt/homebrew/bin/node --path /opt/homebrew/bin:/usr/bin:/bin \
  --output "$OUTPUT"
```
