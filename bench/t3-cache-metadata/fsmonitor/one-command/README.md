# One-command Git fsmonitor token

A 32-byte SHA-1 v2 DIRC file contains the four-byte signature, version 2,
zero entries and the SHA-1 checksum of those 12 bytes. A single writable
`GIT_INDEX_FILE=… git status --porcelain=v1 -z --untracked-files=no` can then
ask Git itself to add an FSMN v2 record. Git supplies the real built-in token
and the empty EWAH bitmap. No index-entry validity is inferred from obtaining
that token. [Git index format](https://git-scm.com/docs/gitformat-index)

The MacBook runs used the public 6,001-file T3 fixture on APFS and Homebrew Git
2.55.0. Two real linked worktrees shared a repo-local fsmonitor opt-in, with
`core.trustctime=false` and `core.checkstat=minimal`. Four pairs per daemon
starting state alternated arm order and worktree. Each pair also ran the
missing-alternate-index control.

The reference was explicit daemon start when stopped, native
`read-tree --empty`, then normal status. The synthesized arm generated the
header locally and ran status with the daemon stopped or already running.
The setup timer includes the alternate temp directory, file creation or
`read-tree`, status process with captured output, validation and cleanup.
A cold start is charged inside setup. A running daemon is a precondition.

| Median timing | Daemon stopped | Daemon already running |
| --- | ---: | ---: |
| Reference token setup | 42.98 ms | 21.59 ms |
| Synthesized index token setup | 37.13 ms | 23.89 ms |
| Paired setup saving from synthesis | 7.31 ms | 0.26 ms |
| Reference token, proof and installation | 318.80 ms | 296.20 ms |
| Synthesized token, proof and installation | 314.89 ms | 308.24 ms |

The synthesized arm was faster in all four cold setup pairs. The four
already-running pairs split evenly. Git persisted a valid token in all eight
synthesized and all eight reference trials. With no alternate index, status
exited successfully and ensured a daemon was running, but left the index
absent in all eight controls.

The harness held the actual linked worktree's `index.lock` while issuing the
alternate token, independently verifying each Git blob, rechecking the
original index and publishing the backdated candidate by atomic rename. It
verified cooperative Git writer refusal in four trials while the lock existed.
Full byte and mode proof took 263–321 ms. All 16 installed candidates detected
an immediate same-second, same-size edit with exact mtime restoration through
an explicit path invalidation. An independently initialized Git index without
fsmonitor agreed. Four sibling controls confirmed independent daemon identities
and clean status in the untouched worktree. Both worktrees were restored,
study daemons stopped and temporary directories removed.

```sh
/usr/bin/python3 run.py /path/to/pinned-fixture > results.json
```

[Raw observations](results.json)
