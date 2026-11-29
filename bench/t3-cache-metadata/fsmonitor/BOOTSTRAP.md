# Git fsmonitor bootstrap from an empty index

Homebrew Git 2.52.0 on the Mac mini issued a usable checkout-local fsmonitor
token from a separate empty index. This let the first tracked status use the
daemon after independent file verification. The 6,001-file APFS fixture was
the same pinned T3 tree as the [direct priming test](README.md).

With the daemon already running in the target checkout,
`GIT_INDEX_FILE=… git read-tree --empty` created a native v2 index with zero
entries. One writable `git status --untracked-files=no` using that alternate
index added an FSMN v2 record with a real built-in daemon token and a zero-bit
EWAH bitmap. The harness copied the exact Git-written extension to a native
full index, recomputed the SHA-1 footer, backdated it to second 1, and installed
it by atomic rename. The readback decoded 6,001 valid entries. Git produced the
token and bitmap. The extension transfer was a harness operation.
[Git FSMN format](https://git-scm.com/docs/gitformat-index#_file_system_monitor_cache)

The verification pass compared all 114,354,961 file bytes against the committed
Git blob IDs and checked executable modes and before/after file stats.
Assertion and diagnostic reads outside the timed phases are excluded.
Timings include file verification and Git process startup.

| Clean trial after materialization | Default | Relaxed stat checks |
| --- | ---: | ---: |
| Native empty-index token | 29.29 ms | 29.34 ms |
| Independent file proof | 366.55 ms | 365.34 ms |
| Candidate installation | 2.48 ms | 2.50 ms |
| First tracked status | 21.74 ms | 21.88 ms |
| Sum of these steps | 420.07 ms | 419.06 ms |

Daemon startup took 11.96 and 12.40 ms separately. Three warm status calls per
profile took 14–21 ms. Moving token acquisition **before** materialization made
the monitor replay 6,400 events and invalidate all 6,001 path entries in each
profile. Those first statuses took 790 and 789 ms, after file verification.

## Correctness controls

Each case ran once with default stat settings and once with
`core.trustctime=false` and `core.checkstat=minimal`.

- Same-size, exact-restored-mtime edits before the token or before verification
  caused the verifier to reject publication.
- A same-second edit after the verifier passed the target file, but before it
  finished the tree, was found by Git via explicit fsmonitor path invalidation.
  The same held for edits just after proof and for an executable-bit change.
- Restarting the daemon invalidated the old token and triggered Git's full
  tracked scan. The separate stopped-daemon trial wrote the edit during an
  actual capture gap. Both edits were found, with first status taking 764–809 ms.
  Kernel buffer overflow and silent FSEvents loss remain untested.
- An independently initialized Git index agreed with all status results.
  Both daemons were stopped and private checkout removal was verified.
  [Git fsmonitor fallback](https://github.com/git/git/blob/v2.52.0/fsmonitor.c#L601-L660)

This experiment used two primary checkouts. A separate [linked-worktree study](linked/README.md) tested checkout-local daemons, sibling tokens and native Git fallback. The two clean samples measure this harness with
full byte proof on warm fixture files.

```sh
/usr/bin/python3 bootstrap.py /path/to/pinned-fixture > bootstrap-results.json
```

[Raw bootstrap observations](bootstrap-results.json)
