# Keeping Git’s file monitor alive across T3 checkouts

A background helper let packaged T3 use Anton’s verified seed without rescanning 6,001 files. With Git’s built-in monitor enabled in the shell, checkout plus first status improved on the Mac mini and regressed on the MacBook Pro. T3’s built-in cache returned the checkout sooner on both hosts.

![Median repeat checkout and checkout plus first status on both Macs, with Git monitoring enabled](monitor-comparison.png)

## Packaged results

All times are medians in milliseconds. Each row covers six verified repeat cache hits across two fresh profiles with reversed route order. The combined measure sums the two operations within each request before taking the median. The external shell ran native Git. “Release” means unmodified Anton alpha.4. “Service” means the released materializer plus a test adapter, a verified seed and a Git monitor started independently of T3.

| Host | Shell monitor | Route | Checkout RPC | First status | Combined |
| --- | --- | --- | ---: | ---: | ---: |
| Mac mini | Default | T3 built-in | 244 | 32 | 278 |
| Mac mini | Default | Anton release | 1,881 | 32 | 1,912 |
| Mac mini | Default | Anton service | 728 | 1,368 | 2,100 |
| MacBook Pro | Default | T3 built-in | 222 | 28 | 251 |
| MacBook Pro | Default | Anton release | 1,572 | 27 | 1,598 |
| MacBook Pro | Default | Anton service | 668 | 1,167 | 1,839 |
| Mac mini | Enabled | T3 built-in | 281 | 1,103 | 1,385 |
| Mac mini | Enabled | Anton service | 735 | 36 | 772 |
| MacBook Pro | Enabled | T3 built-in | 241 | 32 | 274 |
| MacBook Pro | Enabled | Anton service | 601 | 31 | 632 |

The main comparison covers 80 actual `vcs.createWorktree` RPCs on T3 nightly `.5413`. Each profile’s first checkout was unprepared. All 80 matched the requested branch, HEAD, complete byte and mode manifest and clean Git status. Every repeat shared all 6,001 tracked files with its cache. Editing a checkout preserved its siblings and source. The service handled all restored-mtime controls in these trials. Raw data includes cold requests and time from the first response to a ready cache, including seed certification. With client monitoring enabled, that median was 2,522 ms for Anton versus 1,101 ms for T3 on the mini, and 1,312 versus 70 ms on the MacBook. [Mini default](mini-default.json) · [MacBook default](macbook-default.json) · [Mini enabled](mini-monitor.json) · [MacBook enabled](macbook-monitor.json)

## Why the two hosts differ

In a separate first-status trace on the mini, Git started a different file-monitor daemon after each of three native T3 hits. The monitor query took 1,067 to 1,070 ms. Git’s refresh scanned zero files. With the independent service, the same queries took 11 to 13 ms and started no daemon. On the MacBook neither route started a daemon during first status. Both took about 30 ms. The mini used Git 2.52.0 on macOS 27.0.1 and the MacBook used Git 2.55.0 on macOS 27.2.1. The trials establish the restart cost on the tested mini. They do not isolate a Git or macOS version change. [Mini status traces](mini-status.json) · [MacBook status traces](macbook-status.json)

Starting Git’s monitor inside the checkout command failed to carry its token into T3’s next command. On the mini all three verified handoffs from that route received a full invalidation from a different daemon. The foreground refresh rescanned all 6,001 files. Moving the token issuer into a separate process kept the same monitor instance alive and eliminated all six foreground scans in the matched service run. A shell with monitoring disabled still performed the full check on its first status. [Child-process control](mini-child.json) · [Standalone edit and daemon-loss tests](../README.md)

## Using the same T3 cache with a Rust background watcher

A smaller experiment kept T3’s own cache and Git index. A Rust process watched the private profile using macOS kernel directory notifications. When Git published a linked worktree, the watcher checked the administrative back-link and the repository’s existing monitor setting, then started Git’s monitor. T3 ran its ordinary Git executable throughout. All 16 watched worktrees acquired a running monitor. The same pinned cache provided the storage sharing in both arms.

![Repeat T3 checkout and first status with and without the Rust watcher](watcher-comparison.png)

| Host | Native checkout → with watcher | Native first status → with watcher | Native combined → with watcher |
| --- | ---: | ---: | ---: |
| Mac mini | 267 → 270 ms | 1,117 → 38 ms | 1,395 → 308 ms |
| MacBook Pro | 242 → 226 ms | 33 → 34 ms | 274 → 260 ms |

The watcher removed the mini’s restart delay in all six repeat requests. The MacBook already returned a fast first status. The small timing difference there needs a larger sample. An intermediate experiment synchronously started the daemon before T3’s refresh. On the mini that reduced combined time from 1,403 to 411 ms but raised checkout time from 279 to 374 ms. On the MacBook it raised combined time from 263 to 385 ms. The asynchronous watcher avoids the synchronous startup call on the checkout path. [Rust watcher](watcher.rs) · [Mini trials](mini-watcher.json) · [MacBook trials](macbook-watcher.json) · [Mini synchronous control](mini-resident.json) · [MacBook synchronous control](macbook-resident.json)

Each watcher series used two reversed pairs per Mac with one cold create and three repeat requests in every private profile. All 32 checkouts in the asynchronous comparison matched branch, bytes, mode and clean status. The background process is scoped to the test fixture. Production directory discovery, retained allocation including monitor state, full device I/O, CPU, and browser thread-open impact are unqualified.

## Immediate edit detection

One separate profile per route and host made a same-size, one-byte edit immediately after each repeated RPC returned. The harness restored the precise modification timestamp and asked native Git for status before the usual content validation. It compared Git’s response with a fresh index built independently from HEAD. The three repeats used default stat settings, then a command-local `core.trustctime=false`, then `core.checkStat=minimal`. The table combines two observations per setting, one per Mac.

| Route | Default settings | Ignore ctime | Minimal stat checks |
| --- | ---: | ---: | ---: |
| Stock Git through T3 | 2/2 detected | 0/2 | 0/2 |
| T3 built-in | 0/2 | 0/2 | 0/2 |
| T3 built-in with Rust watcher | 0/2 | 0/2 | 0/2 |
| Anton verified seed and independent monitor | 2/2 | 2/2 | 2/2 |

Every oracle detected the edit and the restored worktree bytes matched the expected manifest. T3’s native cache reported a clean status for the immediate edit even with default stat settings. The watcher inherited that behavior. Anton’s verified seed detected all six edits, but its checkout remained slower. This compatibility gap keeps the upstream integration on hold. [Mini edit controls](mini-edits.json) · [MacBook edit controls](macbook-edits.json) · [Mini verified seed](mini-service-edits.json) · [MacBook verified seed](macbook-service-edits.json)

## Scope and reproduction

These are research adapters. The shipping Rust package declines repositories with `core.fsmonitor` enabled. To isolate the handoff in a disposable profile, the harness keeps the materializer’s Git settings eligible and enables monitoring for T3’s Git commands. The shell setting varies independently. The service uses an owner-only socket and Git’s own daemon. It certifies the released seed once and pays for daemon startup, a fresh token, APFS metadata checks and index installation during every repeat RPC. The native T3 route uses the packaged cache unchanged. This study measures checkout and Git status. Browser thread navigation, whole-device I/O, CPU and total disk allocation were outside its timing runs.

Use the public source fixture on branch `main`, the packaged [T3 Apple Silicon binary](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261128.5413), the released [Anton alpha.4 binary](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.4), and Homebrew Git, Python 3 and Node. Run from the repository root with an empty work directory on APFS. Use the executable named `strata-worktrees` from the archive.

```sh
study="$PWD/bench/t3-cache-metadata/clone-proof/anton-seed"
work=$(mktemp -d)
mkdir "$work/profiles"
patch -s -o "$work/measured.py" bench/t3_builtin_cache.py < "$study/rpc/profile.patch"
cp bench/results/checkout-macos-rc4-5413/run.py "$work/checks.py"
cp bench/first-reads/refresh-attribution/measure.py "$work/"
rustc --edition=2021 -O "$study/../proof.rs" -o "$work/proof"
export PYTHONPATH="$study/rpc:$work:$PWD/bench"
ulimit -n 1024
python3 "$study/rpc/rpc.py" --rust "$ANTON" --t3 "$T3" --fixture-repo "$FIXTURE" \
  --proof "$work/proof" --scratch "$work/profiles" --output "$work/default.json"
python3 "$study/rpc/rpc.py" --rust "$ANTON" --t3 "$T3" --fixture-repo "$FIXTURE" \
  --proof "$work/proof" --scratch "$work/profiles" --output "$work/enabled.json" \
  --client-monitor --orders 'service,builtin;builtin,service'
```

Pass `--status-trace` for per-command monitor diagnostics. The `token` route reproduces the child-process control. Each invocation uses private repositories, command adapters and T3 profiles.

To reproduce the background watcher, compile the standalone Rust source on macOS and run two reversed pairs with the native cache.

```sh
rustc --edition=2021 -O "$study/rpc/watcher.rs" -o "$work/watcher"
python3 "$study/rpc/rpc.py" --rust "$ANTON" --t3 "$T3" --fixture-repo "$FIXTURE" \
  --proof "$work/proof" --scratch "$work/profiles" --output "$work/watcher.json" \
  --watcher "$work/watcher" --client-monitor --status-trace \
  --orders 'watcher,builtin;builtin,watcher'
```

Pass `--immediate-edit` with `--orders stock,builtin,watcher,service` to run the restored-mtime controls. Keep edit-control timings separate from the clean-worktree series.
