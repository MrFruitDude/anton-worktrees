# Git status scheduling in Linux T3 .5452

Linux packaged T3 `v0.1.14-nightly.20261129.5452`, Git 2.56.0 and ext4. The isolated profile ran eight authenticated `vcs.createWorktree` requests against the pinned 6,001-file public T3 fixture. The source worktree had 1,201 unstaged edits. Each fresh checkout had the requested branch, expected commit and clean Git status. Four requests ran without an explicit status client. For the other four, two clients repeatedly fetched local status for the source worktree while checkout was in progress. [Trace timings and Git process IDs](results.json)

The trace recorded native Git command start and exit timestamps, process IDs, ancestry and repository paths. A positive control launched real `git status` and `git diff-index` on the source and measured 27.8 ms of simultaneous process lifetime. Process lifetimes include I/O waits and other blocked time.

| Request group | Requests | Source status or diff-index overlapped foreground refresh | Fresh-checkout status or diff-index overlapped foreground refresh |
| --- | ---: | ---: | ---: |
| No explicit status client | 4 | 1 | 0 |
| Independent local status clients | 4 | 4 | 0 |

In one request without explicit status load, source `diff-index` overlapped the fresh checkout's forced index refresh by 420 ms. Under explicit status load, each request had 60–637 ms of maximum single-process overlap with source Git. The source and fresh checkout share a repository and have separate worktree indexes.

The packaged checkout handler starts a detached source refresh after the core checkout, which awaits its foreground index refresh. A source status refresh launches native status and diff-index concurrently. Detached work from earlier operations and independent status callers can therefore execute alongside a later checkout's refresh. The process timings identify the tree each command operated on. The timings do not identify which server fiber initiated every source Git process. [Checkout RPC handler](https://github.com/pingdotgg/t3code/blob/58a4e599629d8cb5eaf8e61145ce8c790e4b1236/apps/server/src/ws.ts#L1991-L1994) · [Post-create status scheduling](https://github.com/pingdotgg/t3code/blob/58a4e599629d8cb5eaf8e61145ce8c790e4b1236/apps/server/src/ws.ts#L3452-L3469) · [Parallel status and diff-index](https://github.com/pingdotgg/t3code/blob/58a4e599629d8cb5eaf8e61145ce8c790e4b1236/apps/server/src/vcs/GitVcsDriverCore.ts#L3550-L3576)

## Limiting simultaneous source reads

A disposable Git wrapper gave source-tree status and diff-index either a shared lock or a single exclusive lock. The wrapper starts the requested native Git process, waits for it to finish, and forwards its status and output. It leaves checkout, index refresh and other Git commands untouched. Each of four fresh profiles completed three creates and two explicit local status calls per create. The first block ran shared then exclusive. The second reversed that order. [Paired timings and native process completion records](cap-results.json)

| Block | Source-read policy | Median create response | Median create and both client status responses |
| --- | --- | ---: | ---: |
| 1 | Shared | 1,766 ms | 2,511 ms |
| 1 | Exclusive | 1,802 ms | 2,578 ms |
| 2 | Exclusive | 1,787 ms | 2,952 ms |
| 2 | Shared | 3,850 ms | 3,850 ms |

The exclusive lock removed all measured source status/diff-index pair overlap. The shared arm recorded 12 such process pairs within the observation windows. The exclusive arm still ran source Git concurrently with the fresh checkout's foreground refresh. The two blocks disagreed on timing, so this test does not establish a repeatable response-time improvement. Each arm let the packaged server decide how many Git processes to spawn. Every process the wrapper handled exited successfully.

## Reproduce

Run `run.py` with `--t3` set to the Linux .5452 binary, `--bundle` to the pinned fixture, and private `--scratch` and `--output` paths. Add `--cap-matrix` for the reversible source-read limit. The runner requires Git Trace2 and Node's built-in WebSocket support. Profiles and raw traces are removed after the reduced result is written. [Runner](run.py) · [Git wrapper](git-limiter.py)
