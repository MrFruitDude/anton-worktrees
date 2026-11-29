# Returning a verified worktree sooner

Keeping the checkout verifier running saved 92 ms on the Mac mini and 101 ms on the MacBook Pro. Each warm checkout still verified all 6,001 files. Native T3 returned the checkout sooner on both hosts.

![Median repeat checkout and checkout plus first Git status on the Mac mini and MacBook Pro](checkout.png)

| Median warm time | Mac mini checkout | Mac mini checkout + first status | MacBook checkout | MacBook checkout + first status |
| --- | ---: | ---: | ---: | ---: |
| T3 built-in | 288 ms | 1,429 ms | 274 ms | 312 ms |
| Anton with a new helper process per hit | 724 ms | 759 ms | 654 ms | 687 ms |
| Anton with one verifier per profile | 632 ms | 667 ms | 554 ms | 590 ms |

The remote call creates a real linked worktree. The status measurement starts a separate Git client. Git's file monitor was enabled in these private profiles. The mini paid a monitor restart on the first status with native T3. The two hosts differed substantially on that step. The checkout improvement within Anton held in both trial orders on each host. Each table cell covers six warm hits in two independent profiles and each arm also paid for two first checkouts. [Mini samples](mini-inline.json) · [MacBook samples](macbook-inline.json) · [Earlier daemon-lifetime controls](../rpc/README.md)

Git's foreground refresh now took a median 15 ms on the mini and 5 ms on the MacBook. After subtracting both the verifier body and the foreground refresh from each warmed request, 536 and 479 ms remained. Those residuals include Anton materialization and T3 orchestration. Even eliminating the entire verifier would leave a substantial checkout gap. [Mini phase samples](mini-inline.json) · [MacBook phase samples](macbook-inline.json)

Native timers on the same source tree subsequently identified the largest measured cost. Applying fresh checkout metadata took 219 ms on the mini and 199 ms on the MacBook. Starting and dispatching the Rust executable added about 2 ms. [Materializer phases and matched controls](phases.md)

## What changed

The first experiment replaced a temporary Git index and two Git commands with a Rust client that asks the worktree's existing Git daemon for a cursor. The cursor records where Git should start looking for subsequent changes. Median token acquisition after daemon startup fell from 33 to 12 ms on the mini and from 29 to 11 ms on the MacBook. The lower token cost alone gave mixed whole-checkout results. The first invocation of the new executable took over 90 ms on both hosts. The measured checkout includes it. [Mini token comparison](mini-rpc.json) · [MacBook token comparison](macbook-rpc.json)

The second experiment kept the verifier in its service process and used a small Rust client to notify it. The service reads the current receipt, acquires the cache and Git index locks, gets the cursor, compares every tracked file to the certified immutable APFS seed, then publishes the index. Git can fall back to its usual content check when the monitor stops. This benchmark adapter supports a pinned SHA-1 fixture of regular files and executable bits. The downloaded Anton alpha.4 Rust binary still performs the checkout. The harness enables monitoring for T3 and its clients and gives the materializer its usual eligible Git configuration. The persistent test service uses Python. [Rust monitor client](token.rs) · [Rust service client](notify.rs) · [Verifier](../rpc/helper.py)

Each Mac passed seven standalone controls covering restored timestamps, edits either side of verification, a disabled monitor and a restarted daemon. The separate missing-client control obtained a genuine Git-issued token. In the packaged app, each Anton adapter detected all three immediate same-size edits per host, including calls with `core.trustctime=false` and `core.checkStat=minimal`. Every measured check used independent file contents and Git status. [Mini controls](mini-controls.json) · [MacBook controls](macbook-controls.json) · [Packaged mini edit checks](mini-inline-edits.json) · [Packaged MacBook edit checks](macbook-inline-edits.json)

## Disk and CPU

Each arm below used two fresh dedicated APFS images. The figures are means for a source checkout, Git catalog, four linked worktrees, checkout cache, and T3 profile. The private home, XDG directories and large Git event log lived outside the image. We stopped the server and worktree monitors, flushed the volume, and measured allocation after ejecting and reattaching it with the cache retained. Device counters include fixture creation, checksum verification, status, edits, service shutdown and the flush. CPU covers the harness and waited-for children. Independent daemon CPU and physical SSD traffic are outside that count.

| Host and route | Retained MiB | Read MiB | Written MiB | Counted CPU seconds |
| --- | ---: | ---: | ---: | ---: |
| Mac mini, native T3 | 414.5 | 367.8 | 482.5 | 26.8 |
| Mac mini, persistent verifier | 303.5 | 588.9 | 470.6 | 32.7 |
| MacBook, native T3 | 417.1 | 365.5 | 520.7 | 16.6 |
| MacBook, persistent verifier | 305.9 | 588.2 | 480.1 | 27.0 |

Anton retained about 27% less space than native T3 on these four-worktree images. The two Anton adapters occupied similar space. Each wrote fewer bytes than native T3 and read about 221 to 223 MiB more. Raw data also records read and write operations. The combined I/O and CPU results keep this experiment outside the default package and upstream T3. [Mini device trials](mini-device.json) · [MacBook device trials](macbook-device.json)

![Retained space, device reads and device writes for four worktrees on both Macs](disk.png)

A second device series included stock Git and inspected the final APFS clone IDs. Anton's cache shared 3,343 of the 6,001 source paths directly with the source on both hosts. Native T3 shared zero with the source. Both cache routes shared all 6,001 files with each of the three repeat worktrees. With four worktrees, the whole-volume saving against stock Git was **2.17× on the mini and 2.15× on the MacBook**. This workload falls short of 10×. [Mini replication](mini-allocation.json) · [MacBook replication](macbook-allocation.json)

| Host and route | Retained MiB | Device read MiB | Device written MiB |
| --- | ---: | ---: | ---: |
| Mac mini, stock Git | 656.9 | 0.7 | 681.7 |
| Mac mini, native T3 cache | 414.4 | 365.4 | 482.1 |
| Mac mini, Anton | 303.3 | 591.9 | 469.8 |
| MacBook, stock Git | 658.9 | 0.1 | 684.6 |
| MacBook, native T3 cache | 417.1 | 365.4 | 519.7 |
| MacBook, Anton | 306.0 | 588.6 | 481.6 |

MacBook checkout timing on the disk images also differed from the regular host filesystem. In the replication, median repeated creation was 599 ms with Anton and 2,144 ms with native T3. On the mini image the respective times were 617 and 409 ms. The faster route depended on the host and storage setup.

## Opening a thread

Using the same released T3 executable and Chrome for Testing 158.0.8127.88, we opened four existing threads with 80 messages each. Every click landed on the expected URL and rendered the final transcript marker. Each row includes 32 warm clicks and eight first visits across two fresh profiles. The timing starts at the sidebar click.

| Host and checkout route | Repeat worktree create | Warm thread open median / p95 |
| --- | ---: | ---: |
| Mac mini, stock Git | 2,371 ms | 42.4 / 54.3 ms |
| Mac mini, native T3 cache | 273 ms | 43.0 / 53.0 ms |
| Mac mini, Anton persistent verifier | 550 ms | 45.2 / 60.2 ms |
| MacBook, stock Git | 1,036 ms | 31.2 / 42.5 ms |
| MacBook, native T3 cache | 228 ms | 31.5 / 38.4 ms |
| MacBook, Anton persistent verifier | 505 ms | 31.4 / 39.5 ms |

On this source tree Anton returned warm worktrees sooner than stock Git on both Macs. T3's native cache was faster again. Warm thread medians differed by at most 2.8 ms across all three routes. The largest first-open observation was 1,955 ms with Anton on the mini and 521 ms with native T3 there. Eight first visits per route give limited evidence about tail latency. [Mini browser trials](mini-browser.json) · [MacBook browser trials](macbook-browser.json)

## Reproduce

Use the [packaged RPC harness setup](../rpc/README.md#scope-and-reproduction) for the pinned T3 nightly, fixture, released Anton, prepared Python runner and compiled APFS proof. From the repository root, with its shell variables set, run the following on APFS.

```sh
rpc="$study/rpc/rpc.py"
direct="$study/direct"
rustc --edition=2021 -O "$direct/token.rs" -o "$work/token"
rustc --edition=2021 -O "$direct/notify.rs" -o "$work/notify"
python3 "$rpc" --t3 "$T3" --rust "$ANTON" --fixture-repo "$FIXTURE" \
  --scratch "$work/profiles" --proof "$work/proof" --client-monitor \
  --direct-token "$work/token" --notify "$work/notify" --status-trace \
  --orders 'inline,direct,builtin;builtin,direct,inline' --output "$work/timing.json"
python3 "$direct/controls.py" --anton "$ANTON" --fixture "$FIXTURE" \
  --proof "$work/proof" --token "$work/token" --output "$work/controls.json"
```

Use `--immediate-edit --orders inline` for the separate timestamp tests. Use `--apfs-device` for the remounted volume series, and `--browser-assets` with the directory containing matched Chrome for Testing and ChromeDriver distributions for browser trials. Each profile is disposable. [Mini hardware and binary hashes](mini-environment.json) · [MacBook hardware and binary hashes](macbook-environment.json)
