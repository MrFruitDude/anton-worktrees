# Packaged T3 .5452 vs Anton RC5 on APFS

Mac mini (Macmini9,1, arm64, macOS 27.0.1 build 26A434, APFS), Git 2.52.0 and Node 25.4.0. T3 was the official Apple Silicon release of `v0.1.14-nightly.20261129.5452`. Anton `0.2.0-rc.5` was built on the Mac from `d769c3337cf020c26fab433403de7cf6cbb56adf` with its locked dependencies. [Artifact and build provenance](sources.json)

The benchmark uses the same pinned public T3 source fixture as the earlier .5413 run (6,001 tracked files, 114,354,961 bytes). Two blocks used fresh isolated profiles and reversed the order of stock, built-in cache and Anton. Each profile made one cold and three repeated authenticated `vcs.createWorktree` calls at the same commit, each on a distinct branch. For Anton, T3's built-in cache was disabled and Anton was warmed after the cold create. First status is an external native Git call just after the RPC returns. [Raw timing pairs and checks](results.json) · [Prior benchmark](../../../results/checkout-macos-rc4-5413/README.md)

| Route | Repeats | Warm create median (range) | First status median (range) | Verified warm hits |
| --- | ---: | ---: | ---: | ---: |
| Stock T3 | 6 | 1,264 ms (958–1,695) | 158.1 ms (27.2–638.1) | 0 |
| T3 built-in cache | 6 | 416 ms (383–505) | 34.2 ms (30.9–48.2) | 6 |
| Anton RC5 | 6 | 2,078 ms (1,844–2,232) | 31.4 ms (30.8–33.2) | 6 |

Built-in T3 completed every repeated create sooner than Anton RC5 or stock. Every repeat hit shared all 6,001 APFS clone IDs with its cache payload. Every checkout passed requested branch, expected HEAD, clean first status and full tracked mode and byte manifest checks. The edit control ran on the last warm checkout after all four requests and their first Git status calls. All six profiles detected a one-byte content change of the same length with the exact original mtime restored. The source and three sibling checkouts stayed clean and byte-identical at the edited path. Git restore returned the edited checkout to its original manifest.

On the cold requests, cache readiness was observed 314 and 34 ms after the create response for built-in T3, and 1,232 and 1,955 ms for Anton. This interval includes first external status. The benchmark covers the packaged server RPC on one Mac with one repository and Git version. It does not measure agent startup or checkpoint rollback.

The .5452 source adds an option to finish a delayed index refresh before returning for rollback callers that immediately need the index lock. Standard creates still run an initial forced refresh before returning, and can schedule a second refresh on a copy of the index if the first ends in the same filesystem timestamp second. [Git driver source](https://github.com/pingdotgg/t3code/blob/58a4e599629d8cb5eaf8e61145ce8c790e4b1236/apps/server/src/vcs/GitVcsDriverCore.ts#L6488-L6572) · [Rollback caller](https://github.com/pingdotgg/t3code/blob/58a4e599629d8cb5eaf8e61145ce8c790e4b1236/apps/server/src/orchestration-v2/CheckpointRollbackService.ts#L260-L296)

## Git Trace2 follow-up

Separate trace-enabled profiles reproduced all three warm hits for each cache. Anton's first trace attempt used `GIT_TRACE2_EVENT`, which made its Git shim correctly fall back to stock. The retry set `trace2.eventTarget` in the disposable trial's Git config and verified the cache before attributing timings.

| Warm create component | T3 built-in cache | Anton RC5 |
| --- | --- | --- |
| RPC, three observations | 387 / 378 / 405 ms | 1,899 / 1,908 / 1,960 ms |
| Foreground forced Git refresh | 10.5 / 10.6 / 10.6 ms | 1,279 / 1,303 / 1,363 ms |
| Tracked entries scanned by foreground refresh | 0 / 0 / 0 | 6,001 / 6,001 / 6,001 |
| First external status | 31.5 / 31.5 / 31.8 ms | 31.5 / 31.5 / 33.5 ms |

Built-in warm foreground refresh finished about 14 ms before each RPC returned. All three warm requests ran a second forced refresh after the first external status. These took 11–13 ms and finished 349–578 ms after the RPC returned. Anton's warm foreground refresh finished 17–20 ms before each RPC returned. Its three warm requests completed one forced refresh each. The Trace2 counters are scoped to Git's index refresh region. Cold foreground refresh took 832 ms with built-in T3 and 801 ms with Anton. [Built-in Trace2 events](trace.json) · [Anton Trace2 events](anton-trace.json)

A separate built-in same-size, restored-mtime control passed 7.758 s after the file's original mtime, in a later timestamp second. The six matrix edit controls also ran after initial status, with no instrumented clock boundary.

On a separate synthetic 128-file fixture, stock and built-in T3 both detected a same-size, restored-mtime edit made before first external status. The edits began 0.509 ms and 0.669 ms after their RPC responses, respectively. Both edits fell in the same timestamp second as the response, original file mtime and index mtime. The built-in edited file shared its clone ID with the cache immediately before the write. The other 127 files still shared their clone IDs after the file was restored. [Immediate edit observations](early-edit.json) · [Runner](early-edit.py)

## Immediate edit from an aged cache

On the same 128-file fixture, the harness waited at least 2.5 s after observing the cache before requesting a warm checkout. It used a fresh branch for each Git setting and ran the first external `git --no-optional-locks status` immediately after changing one byte and restoring the original mtime exactly. All six edits began within 0.41–0.85 ms of the RPC return and in the same second as the return and index mtime. [Raw probes](aged-edit.json) · [Runner](aged-edit.py)

| Git configuration | Stock T3 | T3 built-in cache | Built-in donor age at RPC start |
| --- | --- | --- | ---: |
| Default | Detected | Detected | 2.789 s |
| `core.trustctime=false` | Detected | Reported clean | 3.333 s |
| `core.checkStat=minimal` | Detected | Reported clean | 3.739 s |

The built-in checkouts shared the edited file's APFS clone ID with the cache before each write. Their original file mtimes and index entry mtimes were 3.117–3.995 s old at edit, while the index files were only 13–15 ms old. Before the edit, the file and index entry ctimes were 57–74 ms old. The edit advanced file ctime by 57–74 ms. In stock, the original file and index entry mtimes were 98–101 ms old and stayed in the same second as the edit. These observations cover one edit per route and Git setting.

## Immediate edit on the full public fixture

The 6,001-file fixture also had one distinct worktree per route and Git setting. The edit began 0.68–1.12 ms after each RPC, before first external status and in the same second as the RPC and index mtime. The original file mtime was in an earlier second in all nine worktrees. [Raw probes and timestamp seconds](full-edit.json)

| Git configuration | Stock T3 | T3 built-in cache | Anton RC5 |
| --- | --- | --- | --- |
| Default | Detected | Detected | Detected |
| `core.trustctime=false` | Reported clean | Reported clean | Reported clean |
| `core.checkStat=minimal` | Reported clean | Reported clean | Reported clean |

Stock checkout file mtimes were 0.598–1.327 s old at edit. Built-in checkout file mtimes were 4.922–8.877 s old and Anton checkout file mtimes were 1.604–1.836 s old. Both caches shared the edited file's clone ID before the write, and the other 6,000 files still shared after restoration. Anton also recorded one seed hit per warm request. Every restoration matched the original file SHA-256, full checkout manifest and clean Git status.

On the 128-file fixture, stock checkout and index mtimes landed in the edit second and the reduced stat configurations detected the edit. In the full fixture, stock checkout mtimes preceded the edit second and those configurations showed the same behavior on all three routes. The results apply to the observed timestamps and this Git version. [Small-fixture probes](aged-edit.json) · [Full-fixture probes](full-edit.json)

## Reproduce

Build Anton from its pinned source with `cargo build --locked --release`. Use the Apple Silicon release binary and archive, the source fixture checked out on `main` and a disposable APFS directory. The fixture builder recreates the pinned content. Its new bundle may have a different digest, so omit `--fixture-bundle` for a rebuilt fixture. The runner still validates its exact tree and tracked manifest. The recorded Anton binary checksum is specific to this build and can be updated for a new local build.

```sh
python3 bench/discovery-mount/leaf-markers/mac-holdout/run.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" \
  --anton "$ANTON_BINARY" --fixture "$FIXTURE_REPO" \
  --scratch "$PRIVATE_APFS_SCRATCH" --node /opt/homebrew/bin/node \
  --path /opt/homebrew/bin:/usr/bin:/bin --output "$OUTPUT"
```

For the Trace2 follow-up, substitute `trace-run.py builtin "$TRACE_LOG"` for `run.py` in the command. Use `anton` as the first argument for Anton. Trace2 records local paths in the raw log. The accompanying summary retains Git command timings and drops the paths.

[Runner](run.py) · [Trace2 runner](trace-run.py) · [Fixture builder](../../../results/checkout-macos-rc2/harness/build_t3_fixture.py)

For the full edit control, run `aged-edit.py` with `--t3`, `--node`, `--path`, `--scratch`, `--output`, `--fixture` and `--anton`. Omit `--fixture` and `--anton` to run the small-fixture stock and built-in control.
