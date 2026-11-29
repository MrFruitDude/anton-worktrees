# A verified first Git status after a T3 checkout

On the Mac mini, an experimental cache handoff cut repeat checkout plus first clean Git status from **1.47 s to 0.55 s** across two reversed pairs. The checkout request itself took longer, and preparing the cache cost an extra 1.27 to 1.69 s. Both routes used the same T3 .5413 server code and had Git’s built-in file monitor enabled in the fixture repository.

![Paired T3 checkout, cache readiness and device reads](comparison.png)

## What Git verified

The experiment kept an immutable APFS copy of T3’s cached files. At cache creation it verified all 6,001 regular files against the Git index, including their executable bits and 114,354,961 content bytes. T3 continued to clone writable files from its usual cache. After creating a worktree, the prototype took a token from that worktree’s own Git file monitor, then compared the new files with the verified copy using APFS metadata. Git events after the token cover changes during and after this comparison. The prototype used Git’s ordinary writer lock for the index handoff. A conservative index timestamp kept Git’s content-check path available if monitoring stopped.

Each timed restore matched the verified copy on all 6,001 paths. Immediately after handoff the on-disk index had the issued token, 6,001 valid entries and the conservative timestamp. A fresh independently populated Git index supplied the edit oracle. In both Mac mini pairs, T3’s original cache refresh reported the executable-bit change and missed the same-size content edit whose original mtime was restored. The prototype reported both. These app trials used default stat settings. Separate Git-only controls tested same-second edits, later stat overrides, daemon restarts, and independent linked worktrees. [APFS proof and negative controls](../clone-proof/README.md) · [Git token and content checks](../fsmonitor/BOOTSTRAP.md) · [Linked worktrees and daemon recovery](../fsmonitor/linked/README.md)

## Paired application runs

Each fresh profile made one cold request, waited for the cache, then made two verified repeat requests. One repeat was opened clean. The other received a byte edit and a mode change before the first writable Git status. The persistent RPC connection, public fixture, Homebrew Node runtime and installed Git version matched within each pair. The control used T3’s original cache refresh through the same instrumented server bundle. The harness measured completion of the external Git command separately from the RPC.

| Mac mini, milliseconds in pair order | T3 cache | Verified copy |
| --- | ---: | ---: |
| First request until cache ready | 2,400 / 2,432 | 3,674 / 4,125 |
| Clean repeat checkout request | 309 / 319 | 651 / 373 |
| First clean Git status | 1,157 / 1,150 | 40 / 27 |
| Clean repeat checkout plus status | 1,467 / 1,469 | 692 / 401 |
| Edited repeat checkout plus status | 1,387 / 1,444 | 414 / 417 |
| Cache ready plus both repeat operations | 5,254 / 5,345 | 4,779 / 4,942 |

With one repeat including its first status, the cache preparation cost still exceeded the savings in both pairs. The last row adds measured phases and excludes time spent on the independent test oracle. Each profile had two repeat requests. The small sample does not establish a general break-even point. A separate control hashed the entire working tree after every repeat instead of relying on APFS metadata. It detected both edits and spent considerably longer inside the request. [Verified copy trials](witness-results.json) · [Full hash trials](hash-results.json)

## Thread navigation

The real browser reopened two threads in each of the four saved profiles. Each synthetic transcript contained 80 messages. From a sidebar click to the expected last message becoming visible, the 16 warm observations per arm had medians of **39.0 ms with T3 and 37.8 ms with the verified copy**. Initial opens ranged from 106 to 2,406 ms for T3 and 102 to 460 ms for the prototype. The small sample establishes functioning navigation and similar warm times on this host. [Browser observations](ui-results.json)

## Storage and device traffic

On a MacBook, each arm used a fresh private APFS volume containing the Git repository and catalog, T3 profile, private home, cache, all three worktrees and any verification copy. The dedicated virtual-device counters covered checkout, the two first statuses, the independent Git edit oracle, service shutdown and a volume-specific flush. Allocation was measured after eject and remount. The T3 executable and read-only fixture source were outside the image.

| MacBook, first two reversed pairs, mean per volume | T3 cache | Verified copy |
| --- | ---: | ---: |
| Whole-volume growth | 482.68 MiB | 484.63 MiB |
| Virtual-device reads | 243.55 MiB | 365.29 MiB |
| Virtual-device writes | 561.54 MiB | 593.99 MiB |
| Harness and waited-for child CPU | 19.06 s | 13.52 s |

The verification copy used 2.04 and 1.85 MiB more in the two raw pairs (differences rounded). Total allocation varied between pairs with the entire private home on the image. The observed CPU excludes independently reparented daemons. On this MacBook, the first clean Git status in the original cache took 32 ms in both runs. That difference from the mini materially changes the case for enabling the prototype. These are virtual-device counters. Physical SSD traffic and wear were outside the measurement. [Per-profile timings, CPU, allocation and operation counts](device-results.json)

Repeating both pairs confirmed reads within 0.02 MiB across all eight volumes. One pair in the repetition finished with 71.05 MiB less total growth in the prototype. A final matched run moved each private home and XDG directories outside the image to isolate checkout, cache and T3 profile storage. T3 occupied 413.99 and 413.89 MiB above empty. The prototype occupied 415.86 and 416.14 MiB. Removing only its verification copy and remounting reclaimed **2.10 and 2.11 MiB**. A control remount of the stock volumes changed measured allocation by zero bytes. Isolated reads averaged 243.54 versus 365.29 MiB, and writes 485.06 versus 517.10 MiB. [Repeat with on-volume home](device-recheck.json) · [Isolated homes and removal control](device-isolated.json)

## Reproduce

The package SHA-256, embedded server SHA-256 and fixture commit are checked by the runners. Use the [T3 .5413 Apple Silicon package](../../results/checkout-macos-rc4-5413/t3-assets.json), the [6,001-file fixture builder](../../results/checkout-macos-rc2/harness/build_t3_fixture.py), Homebrew Git, Node and Python, and Rust on APFS. Set `PACKAGE` to the extracted package and `FIXTURE` to the fixture checkout. Each command uses an isolated profile and user configuration.

```sh
bench="$PWD/bench"
study="$bench/t3-cache-metadata/monitor-app"
runtime=$(mktemp -d)
export PYTHONPATH="$bench:$bench/t3-cache-metadata/tools"
cp "$study"/{bootstrap_index.py,hook_witness.mjs,witness.py} "$runtime/"
rustc --edition=2021 -O "$study/../clone-proof/proof.rs" -o "$runtime/witness_proof"
python3 "$study/build_witness.py" "$PACKAGE" "$runtime"
T3_BENCH_SERIES=witness python3 "$study/measure.py" "$runtime" "$FIXTURE" --plain --witness
python3 "$study/volume_trials.py" --runtime "$runtime" --fixture "$FIXTURE" --output "$runtime/device.json"
```

Add `--isolate-home` to the volume command for the private-home and removal controls.

For the browser test, place macOS arm64 Chrome for Testing and its matching ChromeDriver in the runtime directory as `chrome-mac-arm64` and `chromedriver-mac-arm64`, then run `python3 "$study/browser_trials.py" "$runtime" witness` after the witness series.

For the separate full-hash series, use a new runtime directory, copy the same Python helpers and `hook.mjs`, and run `build.py` in place of `build_witness.py`. Run `measure.py` with `--plain`. The Rust verifier and Python/JS research adapter are outside the downloadable Anton package. Unsupported index formats, transformed files, cache eviction, silent event loss and user-visible Git behavior beyond the tested controls still need qualification for a default integration.
