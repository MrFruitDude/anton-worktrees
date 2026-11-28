# Time to reclaim space between Linux timer activations

A Linux service prototype continues a repository that reports unfinished work. It gives each enrolled repository one ordinary pass, then rotates among the repositories that still have work. It can start seven extra passes during the first two seconds of repository processing. Each pass commits separately and keeps the existing limits of 2,048 files, 128 MiB of comparison budget and two Git indexes. An in-flight pass can run past two seconds. The worker checks enrollment before each continuation. Idle repositories keep the 15-minute interval. Manual `maintain` keeps its single-pass behavior. [Rust source](https://github.com/MrFruitDude/anton-worktrees/tree/0980dcb034dd7550c8df1d5a30257142056c8aa8)

## Matched worktrees

One main checkout and eight linked worktrees held the same 640 files of 8,192 bytes each. One linked checkout had a same-size private edit with its original mtime restored. Four pairs alternated which arm ran first. The same optimized Rust executable ran with nice 15 and idle I/O priority. The single-pass arm used the ordinary command. The backlog arm used the arguments from its experimental systemd unit.

| Across four pairs | Single pass | Backlog |
| --- | ---: | ---: |
| Timer activations to finish, in trial order | 7, 7, 7, 7 | 1, 1, 1, 2 |
| Median elapsed with a 250 ms test interval | 4.02 s | 1.01 s |
| Median time executing worker commands | 2.52 s | 1.01 s |
| Median worker and child CPU | 0.524 s | 0.501 s |
| Tracked data before and after, every arm | 45.00 → 5.01 MiB | 45.00 → 5.01 MiB |
| Slices per subsequent idle activation | 1 | 1 |

All eight runs finished the same seven slices, checked 5,120 exact candidates and recorded 41,934,848 accepted bytes. Hashes matched across all 5,760 paths, Git detected the private edit, and the other trees stayed clean. Allocation is the union of FIEMAP file-data extents. Metadata, Git and SQLite are outside that number. Trials ran on a busy host. The elapsed result includes the shortened timer. At the installed interval, six 15-minute waits would separate seven activations, compared with zero or one wait observed for backlog. Real-time 90-minute schedules were not exercised. [Raw trials](results.json) · [Runner](run.py)

A separate real systemd user manager ran the fixture in disposable, low-priority units. Two activations completed three and four slices, and five idle activations each ran once. A two-repository probe removed one registration during the first round. The removed repository received one visit, and the other continued. The previous installed service upgraded in place in an isolated installer test. The native Rust suite passed 34 tests on rerun. On the first full suite a one-block range test recorded seven of eight expected accepted blocks. Twelve separately traced repeats passed all eight. The original syscall result is unknown. [Systemd reports](systemd.json) · [Unregister probe](https://github.com/MrFruitDude/anton-worktrees/blob/0980dcb034dd7550c8df1d5a30257142056c8aa8/tests/backlog_maintain.py)

## Packaged T3

![Measured time to finish maintenance and navigate a T3 thread](comparison.png)

Nine disposable Linux profiles of T3 nightly `.5399` rotated stock, single-pass and backlog through all three execution positions. The test started one low-priority worker activation as the browser began its first timed click. Each profile had a separate nine-checkout backlog and four real T3-created worktrees. Every click verified the URL and final transcript marker in Chromium. All 36 app checkouts passed their Git and file checks. Each corresponding profile began with the same generated files.

| Warm thread open | Stock T3 | Single pass | Backlog |
| --- | ---: | ---: | ---: |
| Median across 72 clicks per arm | 156 ms | 130 ms | 132 ms |
| Nearest-rank p95 | 393 ms | 389 ms | 482 ms |
| Click requests spanned by a running worker | 0 | 51 | 54 |

The backlog worker started three slices in the first profile and one in each later profile. Host load and caching varied across profiles. The higher pooled p95 and reversing profile medians leave the T3 latency requirement open. Process lifetime confirms overlap with an HTTP request. It does not measure individual filesystem calls inside a click. [Per-click data](browser.json) · [Browser runner](browser.py)

On four isolated virtual devices, backlog used five timer activations where single-pass used seven. Both modes read about 50.8 MB and reached the same physical allocation. Backlog wrote 32,768 and 163,840 more bytes in the two pairs. All twenty post-completion checks generated zero device I/O. The faster drain time changed arms between the pairs. [Device counters and controls](device/README.md)

## Linux idle CPU policy

A second nine-profile rotation compared stock T3, the backlog worker at nice 15 and the backlog worker under Linux `SCHED_IDLE`. All managed profiles used idle I/O priority. The browser verified the kernel scheduling policy from the running worker PID. Each arm supplied 72 warm clicks.

| Linux scheduling arm | Pooled median / p95 | Profile medians, in execution order |
| --- | ---: | ---: |
| Stock T3 | 110 / 343 ms | 235 / 97 / 92 ms |
| Backlog, nice 15 | 97 / 304 ms | 155 / 70 / 97 ms |
| Backlog, idle CPU | 85 / 129 ms | 69 / 86 / 105 ms |

The idle CPU policy had the lowest pooled p95. It beat nice 15 on median in the first block and took longer in the other two. Host one-minute load averages at first open ranged from 12.4 to 23.4. Both worker policies ran one slice in their first two profiles and six in their last. The operating system applied the requested policy and the extra passes overlapped thread navigation. The per-profile results vary too much to establish faster T3 thread opens.

Two preliminary policy test launches ended during setup with a CLI JSON error and a missing sidebar. For the completed series the harness pinned a separate copy of the worker executable, prepared the backlog before issuing the pairing credential, and waited for the sidebar before timing clicks. The initial scheduling study above uses its original setup. [All policy samples and process checks](cpu-policy.json)

## Reproduction

Use a scratch directory on Btrfs. The runner sets the no-compression flag only on its new disposable fixture. A private home isolates Git configuration and worker enrollment.

```sh
cargo build --release --locked
python3 bench/backlog-service/run.py --binary "$ANTON" --scratch "$SCRATCH" --output "$RESULTS" --pairs 4
python3 bench/backlog-service/run.py --binary "$ANTON" --scratch "$SCRATCH" --output "$SYSTEMD" --systemd-smoke
python3 bench/backlog-service/browser.py --binary "$ANTON" --t3 "$T3" --scratch "$SCRATCH" --output "$UI_RESULTS"
python3 bench/backlog-service/browser.py --policy-compare --binary "$ANTON" --t3 "$T3" --scratch "$SCRATCH" --output "$POLICY_RESULTS"
```

Build the binary from the linked experiment revision and run the scripts from the checkout containing this report.
