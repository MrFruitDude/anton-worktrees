# Where Anton spends checkout time

Claude Opus 5.5 attributed the remaining gap to the materializer and proposed keeping it running. Two native probes on the same Macs narrow that diagnosis. The largest measured step is restoring ordinary file timestamps and flags after the clone.

| Median time in milliseconds | Mac mini | MacBook Pro |
| --- | ---: | ---: |
| Extra process cost to dispatch the same no-op | 2.2 | 1.6 |
| Checks and staging before clone | 9.9 | 8.4 |
| APFS directory clone | 41.3 | 51.9 |
| Apply checkout metadata | **219.4** | **198.8** |
| Recheck checkout inputs | 8.3 | 8.2 |
| Register with Git and publish | 28.6 | 29.1 |
| Entire timed materializer command | 317.1 | 302.0 |
| Entire downloaded release command | 312.1 | 333.1 |

The startup probe measured 50 balanced warm blocks per Mac. Each launched the downloaded alpha.4 binary, native Git, a no-op and the dispatch controls. The 2.2 and 1.6 ms figures are paired differences between launching the no-op directly and passing through Anton. They cover executable startup and dispatch as seen by a local subprocess caller. A resident service could also cache work, but removing this launch alone cannot account for the earlier 92 to 101 ms improvement from removing Python helper launches. [Mini startup](mini-startup.json) · [MacBook startup](macbook-startup.json)

For the phase measurements, we rebuilt the alpha.4 source with five timers and paired six warm attached checkouts with six from the downloaded release on each host. All 24 matched across path, mode, bytes, branch, HEAD and clean Git status. The binary calls APFS once to clone the directory tree. It then visits individual files and directories to remove the immutable flag and set fresh birth, access and modification times. This pass took 66–69% of the timed command. These are standalone materializer measurements. The packaged RPC includes additional T3 work. [Timer patch](alpha4-phases.patch) · [Mini samples](mini-materialize.json) · [MacBook samples](macbook-materialize.json)

## Two workers inside packaged T3

We applied the existing two-worker metadata patch to the alpha.4 source and used the persistent verifier in both Anton arms. Both binaries came from the same local compiler and release profile on each host. Each route used two private profiles with three verified warm hits per profile. Every checkout matched the public fixture, and default Git plus both timestamp-setting overrides detected immediate same-size edits on both Macs.

| Warm checkout median | Mac mini | MacBook Pro |
| --- | ---: | ---: |
| Native T3 cache | 293 ms | 272 ms |
| Anton, one metadata worker | 557 ms | 542 ms |
| Anton, two metadata workers | 519 ms | 508 ms |

The two-worker build saved 38 and 34 ms in the packaged application. It won all four paired profile medians. Checkout plus first status with two workers was 554 ms on the mini and 540 ms on the MacBook, versus 1,402 and 309 ms with native T3. The worktree creation target remains open on both ordinary host volumes. [Mini timing](mini-parallel.json) · [MacBook timing](macbook-parallel.json) · [Mini edits](mini-parallel-edits.json) · [MacBook edits](macbook-parallel-edits.json)

Across two remounted images per arm on each Mac, the second worker changed retained space by less than 0.2 MiB. Mean device writes fell 1.6 MiB on the mini and 2.7 MiB on the MacBook. Reads rose from 590.9 to 616.4 MiB on the mini and from 588.2 to 588.3 MiB on the MacBook. Counted CPU fell from 34.0 to 30.8 seconds on the mini and rose from 22.4 to 22.9 seconds on the MacBook. These four-worktree totals include fixture setup and verification. This version remains experimental. [Mini device trials](mini-parallel-device.json) · [MacBook device trials](macbook-parallel-device.json)

## Reproduction

Apply the timer patch to a private checkout of tag `v0.3.0-alpha.4` and build with `cargo build --locked --release`. Pass the resulting binary as `--timed` to [materialize.py](materialize.py), along with `--anton` for the downloaded release, `--bundle` for the pinned public T3 fixture, and `--output`. The [startup probe](startup.py) takes `--anton` and `--output`.

For the packaged experiment build the same tag twice with the same toolchain and apply the [two-worker patch](../../../../checkout-parallel-apfs/parallel.patch) to the second build. Add `--rebuilt-anton` and `--parallel-anton` with the two paths to the [RPC invocation](README.md#reproduce). Use `--orders 'parallel,rebuilt,builtin;builtin,rebuilt,parallel'` and run the immediate-edit controls separately.
