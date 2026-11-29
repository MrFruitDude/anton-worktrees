# Destination read-ahead on APFS

Full-file read-ahead shortened Git's traced warm refresh from 1,377 ms to 812 ms. It saved a median 58 ms across six matched requests with tracing off. The two reversed blocks disagreed, and the saving fell short of the 200 ms request target. Keep this experiment out of the release.

## Packaged T3 results

M1 Mac mini (Macmini9,1), macOS 27.0.1, Git 2.52.0, official arm64 T3 nightly `v0.1.14-nightly.20261129.5452` and Anton RC5 at `d769c3337cf020c26fab433403de7cf6cbb56adf`. The pinned public T3 fixture has 6,001 regular files and 114,354,961 bytes. Each profile started on a new APFS sparse image with an empty checkout cache, then made one cold and three warm creates on separate branches. [Raw trials](results.json)

| Untraced profile order | RC5 warm median | Read-ahead warm median | Built-in T3 warm median |
| --- | ---: | ---: | ---: |
| RC5, read-ahead, built-in | 2,053 ms | 1,776 ms | 584 ms |
| Built-in, read-ahead, RC5 | 1,821 ms | 1,887 ms | 549 ms |

Matched saves by request position were 751, 247 and 162 ms in block one, and −46, −437 and −66 ms in block two. The built-in cache remained much faster.

| Median across untraced profiles | RC5 | Read-ahead | Built-in T3 |
| --- | ---: | ---: | ---: |
| Cold RPC | 2,026 ms | 1,504 ms | 1,656 ms |
| Warm RPC | 1,881 ms | 1,828 ms | 567 ms |
| Sum of four RPCs per profile | 8,010 ms | 7,182 ms | 3,444 ms |
| First external status after warm RPC | 32.1 ms | 32.0 ms | 31.5 ms |
| Warm RPC server and reaped-child CPU | 33 ms | 73 ms | 20 ms |
| Warm RPC device bytes read | 127,668,224 | 127,668,224 | 0 |
| Warm RPC device read operations | 7,452 | 6,006 | 0 |
| Warm RPC device bytes written | 8,181,760 | 9,207,808 | 22,177,792 |
| Warm RPC device write operations | 537 | 645 | 1,563 |

The cold path never used the experimental feature. Cold timings and profile totals reflect host variance. CPU covers T3 and descendants it had reaped at each sample and excludes client CPU, kernel worker CPU and children still running. A 1 MiB uncached positive control verified the APFS image counters for every profile. Counters cover the RPC window on the virtual device. Asynchronous writes can land outside it.

In the separate traced profiles, all three warm foreground refreshes per arm performed exactly 6,001 stats and 6,001 scans. Traced warm RPC medians were 2,040 ms for RC5 and 1,757 ms for read-ahead. The candidate's stamp walk and hint submission took 554–624 ms in that profile. The kernel accepted hints spanning all 6,001 files and 114,354,961 bytes for every warm candidate checkout. RC5 and read-ahead each registered nine warm seed hits across all profiles. APFS clone IDs, clean first status, exact content, restored-mtime edit detection with default Git settings, and peer isolation passed.

A separate direct Anton probe sampled each regular file before first Git status and again after 300 ms. Atime equaled mtime to the nanosecond for all 6,001 files in each arm. Birthtime also matched at Python's float precision. Direct checkout process CPU rose from 343 to 498 ms and elapsed time rose from 344 to 699 ms. Each arm supplied one cache hit for this control. Both worktrees were removed, their caches cleared and the experiment's processes and mounts were gone at cleanup. [Direct control](metadata.json)

The patch schedules advisory reads of each regular file via its already-open private clone directory. Eight threads each have an eight-entry queue. The workers submit `F_RDADVISE` hints using no-follow opens and file-type checks, with no application payload buffer. The checkout process joins the threads before publication or cleanup. The hint return value reports acceptance. Image counters and Git refresh timings measure the downstream effects.

## Reproduce

On Apple Silicon, use a disposable APFS scratch directory, Homebrew Git and Node, and the verified official archive and binary from the [.5452 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452). Reuse the [pinned fixture bundle and harness](../mac-holdout/README.md). Build the plain and candidate binaries from separate checkouts of RC5. Apply [advice.patch](advice.patch) only to the candidate checkout and run `cargo build --locked --release --bin strata-worktrees` in each. The runner enables the experiment in the candidate's disposable T3 service only.

Run from the repository root with absolute paths. If you rebuild the bundle, omit `--fixture-bundle`. The runner still validates the fixture tree, tracked content and file count.

```sh
BENCH="$PWD/bench/discovery-mount/leaf-markers"
export PYTHONPATH="$PWD/bench"
python3 "$BENCH/readahead/measure.py" --runner "$BENCH/mac-holdout/run.py" \
  --scratch "$SCRATCH" --fixture "$FIXTURE" --fixture-bundle "$FIXTURE_BUNDLE" \
  --anton "$RC5" --candidate "$CANDIDATE" --t3 "$T3" --t3-archive "$T3_ARCHIVE" \
  --output "$SCRATCH/results.json"
python3 "$BENCH/readahead/metadata.py" --scratch "$SCRATCH" --fixture "$FIXTURE" \
  --anton "$RC5" --candidate "$CANDIDATE"
```
