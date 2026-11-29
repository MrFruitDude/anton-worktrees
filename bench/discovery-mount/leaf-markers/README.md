# Automatic Git worktree discovery on Linux Btrfs

Anton checks watched folders for ordinary Git worktrees. RC5 rules out a directory at the depth limit when the kernel confirms its `.git` marker is absent. It can then continue through the directory entries it already read. A marker, permission error, symlink or mount boundary still takes the existing verification path. The worker rotates among watched roots and retains the per-pass limits of 128 entries and eight candidate probes, plus a 500 ms deadline checked between operations.

Discovery saves its position by atomically replacing a small cursor file. RC5 lets the filesystem flush that file during normal writeback. A power loss can make the worker repeat some scanning. Enrollment, watch settings and queued warm requests keep their explicit syncs.

![Time and device writes for Linux worktree discovery](discovery.png)

## Cost of finding worktrees

Each fixture had 128 directories at the scan depth. The positive cases used real linked checkouts of an excluded repository so the measurements isolate discovery. Each row gives the median of eight matched pairs. Both executables came from the public x86-64 glibc release archives. Their hashes match their release assets. [Paired measurements](released-timings.json) · [Six package checks](assets.json) · [Runner](benchmark.py)

| Fixture | Elapsed, RC4 / RC5 | Child CPU, RC4 / RC5 |
|---|---:|---:|
| Empty directories | 15.15 / 4.87 ms | 8.80 / 4.21 ms |
| Mixed | 23.67 / 9.96 ms | 12.77 / 8.68 ms |
| All linked checkout markers | 69.83 / 32.94 ms | 34.33 / 28.52 ms |

On a separate 256-directory Btrfs sweep, looking ahead through the current page reduced kernel calls from 8,415 to 2,027. That change alone left device I/O equal. The downloaded RC5 wrote **31.8% fewer bytes** than downloaded RC4 when the harness flushed the filesystem after every pass, or **69.7% fewer bytes** with one flush after the fifth pass. The source-built controls gave the same direction in both schedules. Reads matched within every pair. The counters measure the disposable virtual device, including filesystem metadata. [Kernel calls](syscalls.json) · [Marker-only timings](timings.json) · [Same-source comparison](timings-writeback.json) · [RC4 vs candidate](timings-rc4.json) · [Device, flush and power-loss tests](device/README.md)

Two watched roots containing 600 empty directories, real repositories and excluded paths enrolled the same 13 repositories initially and one more on rescan. All 44 checkouts retained their contents, HEADs and clean status. Guest power cuts recovered both an absent cursor and an earlier saved cursor. The user’s durable watch and enrollment records survived both cuts. [Discovery, interruption and permission controls](controls/README.md) · [Downloaded recovery checks](controls/released-recovery.json) · [RC4 to RC5 installation and upgrade](released-upgrade.json)

## Packaged T3

T3 nightly `.5452` used stock Git to create 12 worktrees. After creation, the test gave downloaded RC5 the source and worktree parent as watch roots. Seven ordinary maintenance invocations discovered and processed the checkouts. The union of tracked data extents across source and checkouts fell from **52.00 to 4.25 MiB**, or **12.24×**. Each checkout shared the same starting commit. The fixture included a staged change, an unstaged change, a private untracked file and a descriptor opened before sharing. Git state, bytes, symlinks and independent writes passed. The extent total excludes Git objects, indexes, T3 caches and filesystem metadata. [Downloaded RC5 result](released-t3.json) · [Source-built RC5](t3-rc5.json) · [Native systemd service](released-service.json) · [Runner](t3.py)

In four separate T3 browser profiles, all 144 warm thread revisits reached the expected transcript. Pooled median was 75.2 ms stock and 69.8 ms after Anton maintenance. Pooled p95 was 87.9 and 99.0 ms. These two profiles per arm do not establish a latency improvement. Mixed Rust build outputs remain a separate workload, with 2.52× storage reduction on the earlier native preview. [Browser holdout](ui/README.md) · [Mixed Rust build data](../../cargo-outputs/mixed/README.md) A separate two-pair check verified 19 warm browser clicks overlapped an active downloaded RC5 process. The worker also advanced its discovery cursor in those invocations. [Concurrent browser check](overlap/README.md)

On an Apple Silicon Mac mini, six warm authenticated creates per route on 6,001 public source files took a median of **1,264 ms stock, 416 ms with T3’s built-in cache and 2,078 ms with RC5**. The first external status took 158, 34 and 31 ms, respectively. The faster status followed work already performed inside the RPC. Both cache routes proved physical clone hits. This throughput gap keeps upstream integration open. [Mac holdout and Git timing details](mac-holdout/README.md)

![Foreground Git refresh in warm native T3 and Anton Mac checkouts](mac-refresh.png)

Git Trace2 recorded 6,001 entries scanned in each Anton foreground refresh and zero in T3’s built-in refresh. Claude Opus 5.5 independently attributed about 85% of the traced request gap to this phase and suggested testing full-file read-ahead and the effect of file age. On the 6,001-file fixture, stock, built-in and Anton all detected the default immediate edit and all three reported clean with either reduced Git stat setting. On 128 files with an aged T3 cache, stock caught both reduced-setting edits and T3 reported clean. Each status probe used a fresh worktree. [Large fixture](mac-holdout/full-edit.json) · [Small aged fixture](mac-holdout/aged-edit.json)

An independent build control tested publishing an already prepared native worktree by moving it into place. Both worktrees contained the requested source revision B and had clean Git status. An ordinary timestamp-based Makefile rebuilt a shared binary to B in the fresh checkout. In the aged checkout it ran the previous revision A’s binary. Refreshing the source mtime restored the correct rebuild. This occurred with ordinary Git and Make on both Linux Btrfs and macOS APFS. [Reproducer](controls/standby_make.py) · [Linux](controls/standby-make.json) · [Mac](controls/standby-make-apfs.json)

Opus’s other proposal was to ask APFS to read ahead while Anton prepared the checkout. A private RC5 build requested all 114 MB. The median traced Git refresh fell from 1,377 to 812 ms. Across six matched requests with tracing disabled, the median whole-request saving was 58 ms. Read-ahead won the first block and lost the reversed block. RC5 ships the original checkout path. [Paired trials, CPU, I/O and experimental Rust patch](readahead/README.md)
