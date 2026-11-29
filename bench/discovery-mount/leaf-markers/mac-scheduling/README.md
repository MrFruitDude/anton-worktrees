# Status scheduling during an Anton checkout

Packaged T3 nightly `v0.1.14-nightly.20261129.5452` on an M1 Mac mini, macOS 27.0.1, APFS and Homebrew Git 2.52.0. Anton RC5 came from `d769c3337cf020c26fab433403de7cf6cbb56adf`. Every profile used the public 6,001-file fixture and made one cold checkout and three warm creates. Every warm create had an Anton seed hit, shared all 6,001 payloads with the cache and performed 6,001 foreground refresh scans. Each profile had its own temporary repository, T3 server and session.

## Observed packaged behavior

The default create RPC had zero trace-attributed same-worktree Git overlaps with its foreground refresh in all four requests. The external status in the harness ran afterward. The detector found an overlapping Git status for all three warm requests in the explicit native positive control. [Default and positive control](controls.json)

In two reversed blocks, an extra local `vcs.refreshStatus` RPC was deliberately sent after observing the new worktree's foreground refresh. Each immediate RPC failed on the index lock. Trace2 showed six short same-worktree setup commands per failed attempt, including revision and branch queries. Each command took at most 1.5 ms and none was a status or diff scan. Sending that same RPC after the foreground refresh exited returned the expected branch and a clean status for all six requests. Median joint completion was 1,987 ms for the immediate requests that failed and 2,317 ms for the gated requests that succeeded. These endpoints delivered different results. The scheduled requests are controls for a deliberate race with the packaged local status RPC. [Reversed T3 RPC blocks](status-rpc.json)

## Equivalent native Git work

Both native modes executed the same extra Git status command and received clean output on every run. All six immediate statuses overlapped the foreground refresh. All six gated statuses waited for the refresh to exit. The complete interval also includes the harness's usual first external status.

| Reversed block | Immediate extra status | Gated extra status |
| --- | ---: | ---: |
| Immediate first | 2,054 ms | 1,986 ms |
| Gated first | 2,120 ms | 1,969 ms |

Across six matched request positions, the median saving was 90 ms. The range was a 234 ms regression to a 195 ms saving. This modest effect required deliberately adding a competing native status call. The default packaged route had no similar overlap to remove. [Native timing pairs](native.json)

## Method

Git's disposable global config directed Trace2 to a local file without modifying the launched Git arguments. The watcher resolved the worktree from Trace2 rather than predicting its name. Immediate controls sent the command only after seeing the first forced update-index on the just-created worktree. The sequencing control waited for that same process to exit, up to two seconds, then forwarded the command. If no refresh was observed, the harness dispatched the command after it learned the actual path from the create reply. All recorded gate comparisons saw the refresh and exited the gate before the deadline. No Git command was filtered or replaced with a cached answer. Joint completion includes the entire wait and the requested status invocation.

Same-worktree attribution uses Trace2's repository event. The default test exercised the direct authenticated create API and the harness's first external status. A working-thread subscription, checkpoint rollback and a user browsing an already-active branch were outside this test.

## Reproduce

Build Anton RC5 from the pinned source with `cargo build --locked --release --bin strata-worktrees`. Use the official [T3 arm64 archive](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452), Homebrew Git and Node, the [pinned public fixture](../mac-holdout/README.md), and disposable APFS scratch. Run from the repository root.

```sh
BENCH="$PWD/bench/discovery-mount/leaf-markers"
python3 "$BENCH/mac-scheduling/run.py" --runner "$BENCH/mac-holdout/run.py" \
  --scratch "$SCRATCH" --fixture "$FIXTURE" --anton "$RC5" \
  --t3 "$T3" --t3-archive "$T3_ARCHIVE" --output "$SCRATCH/mac-scheduling.json"
```
