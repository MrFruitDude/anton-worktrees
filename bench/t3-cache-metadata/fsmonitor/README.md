# Git fsmonitor with a backdated APFS index

A live, primed Git fsmonitor made the first read-only tracked status after index
backdating about 20 ms. The prime itself took about 741 ms and did the work before
that first status. Starting a daemon without priming the index left status near
740 ms.

Homebrew Git 2.52.0 on macOS 27.0.1, local APFS, pinned 6,001-file T3 fixture.
Two private checkouts covered Git defaults and
`core.trustctime=false` with `core.checkstat=minimal`.

| Backdated index state | First status, default / relaxed | Warm status, range |
| --- | ---: | ---: |
| Fsmonitor disabled | 768.1 / 764.9 ms | 721–751 ms |
| Daemon running, no on-disk FSMN | 737.9 / 739.9 ms | 736–826 ms |
| Daemon running, primed FSMN | 20.43 / 20.38 ms | 20.06–20.88 ms |

The private daemons started in 12.48 and 11.95 ms. The first writable status
took 740.85 and 742.20 ms and persisted an FSMN v2 built-in token with all 6,001
entries valid. The harness decoded the EWAH bitmap and set the index mtime to
second 1 before read-only status. Each timing includes Git process startup,
excludes untracked-file enumeration and uses one first call plus three warm
calls per state. [Git FSMN format](https://git-scm.com/docs/gitformat-index#_file_system_monitor_cache)

Each profile repeated the same-second edit three times per arm on two tracked
files (6,018 and 71,209 bytes). The write changed ctime and preserved each
file's size and exact mtime. The six primed, backdated trials detected all
12 edits, with fsmonitor tracing showing invalidation of both paths each time.
Tracked status with tracing took 15–22 ms. The disabled backdated and monitored
normal-mtime controls also detected all tested edits. An independently
initialized index agreed with every result. Both original files were restored
and status returned clean.

The measured speedup requires a live daemon and valid entries for the tested
checkout. This test used fresh primary checkouts and kept each token with its
own daemon. Follow-up studies measured [fresh token acquisition and content verification](BOOTSTRAP.md) and [linked worktree isolation](linked/README.md). Both daemons were stopped and their stopped
status was checked before temporary checkout removal. [Git daemon documentation](https://git-scm.com/docs/git-fsmonitor--daemon)
[Raw observations](results.json)

```sh
/usr/bin/python3 probe.py /path/to/pinned-fixture > results.json
```
