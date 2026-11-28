# First-sibling checkout from a sealed APFS donor

**The foreground prototype cut packaged T3's final volume from 194.18 to 105.80 MiB and increased median first-sibling create plus status from 207 to 637 ms.** The twelve-worktree fixture included 16 MiB of stable assets and two sparsely edited files. All 120 worktrees across both trial orders matched stock Git.

![Native T3 and automatic foreground sharing on the matched APFS fixture](comparison.png)

## Results

Mac mini, Apple Silicon, private APFS image per arm. Each row gives the first trial then the reversed trial. The reverse order used the unique-stage interruption fix. Times are medians over three first-unprepared sibling requests per arm per trial. Each sibling then received two repeats.

| Entry point and policy | Create ms | First status ms | Create + status ms | Final MiB | Device writes MiB | Device reads MiB |
|---|---:|---:|---:|---:|---:|---:|
| Installed CLI, warm only | 80 / 79 | 77 / 77 | 157 / 156 | 180.88 / 180.77 | 162.78 / 162.81 | 343.66 / 343.65 |
| Installed CLI, foreground | 348 / 345 | 77 / 77 | 425 / 422 | 103.15 / 103.04 | 115.13 / 114.96 | 451.52 / 451.54 |
| Packaged T3, native cache | 156 / 158 | 39 / 41 | 194 / 207 | 194.27 / 194.18 | 144.77 / 144.67 | 52.04 / 52.04 |
| Packaged T3, warm only | 308 / 315 | 80 / 80 | 388 / 391 | 183.60 / 183.53 | 164.20 / 164.00 | 367.87 / 367.87 |
| Packaged T3, foreground | 568 / 571 | 80 / 80 | 650 / 637 | 105.91 / 105.80 | 116.75 / 116.50 | 475.73 / 475.73 |

**First-sibling device activity in the reversed trial.** The three installed CLI requests together wrote 78.83 MiB with warm-only dispatch and 31.59 MiB with foreground reuse. Reads grew from 1.07 to 108.93 MiB. Under packaged T3 those requests wrote 30.97 MiB with native caching, 79.38 MiB with warm-only dispatch and 31.54 MiB with foreground reuse. Reads were 1.07, 1.07 and 108.93 MiB respectively. These windows include create, first status and a HEAD check, then a device flush. The table's device totals also cover the twelve requests and all background warm passes in the workload.

**Physical sharing.** Every eligible first foreground checkout shared all 32 stable files and 2,534, 2,534 and 2,530 of 2,550 aligned offsets in the changed files with the preceding revision's first exact hit. Native T3 shared the stable files and zero such changed-file offsets. The first stock fallbacks in the warm-only arm shared neither. The two changed files occupied 30.29 MiB across source, seeds and worktrees with foreground reuse, 59.97 MiB with warm-only dispatch and 119.53 MiB with native T3.

## Policy and measurement

Apply [the foreground patch](foreground-recovered.patch) to [the warm implementation at 09532e0](https://github.com/MrFruitDude/anton-worktrees/tree/09532e043bb3782c7c05fd4c54d21875511df0b0). Its installed shim uses the same bounded last-built donor and existing registration lifecycle. Before cloning, each revision has a cap of 2,048 paths, a 256 KiB listing and 64 MiB of blob data. The pair has a cap of 64 changes and 16 MiB of new changed bytes. Unsupported inputs or failed private preparation fall through to normal Git. The limits bound data and entry counts. There is no hard elapsed-time deadline.

The first request for the base used stock Git in all Anton arms. The installed controller then warmed the base. Each sibling first appeared through the public dispatcher before its exact bundle existed. Foreground materialized the private checkout directly and queued the installed controller's regular warm for later requests. It created no full stock duplicate of the stable payload. Git still fully materialized the changed bytes before the verified page replacement. The two subsequent requests had exact seed hits. The harness chose no donors.

The T3 arms used one loopback-only packaged server per private profile and a persistent RPC connection. The native arm verified T3's own checkout cache was enabled. Both Anton RPC arms disabled it and routed Git through the installed shim. CLI arms used detached worktrees. RPC arms used T3's branch creation. The fixture remained on the base revision so maintenance could not prewarm a later sibling by checking HEAD. All three sibling commits shared the base as Git parent. Each trial exercised actual branches, swaps between sibling trees, a Git oracle for all twelve trees, a same-size unstaged edit and an unrelated staged edit per tree.

Final size is whole APFS allocation above the empty remounted volume after edits, including Git, private state, all worktrees and T3 profiles in RPC arms. The installed application adds roughly 0.9 MiB to the Anton setup baseline. Reads and writes are observed image-device counters and depend on OS caching. Two trial orders on one host and one synthetic corpus support a storage tradeoff for this workload. They do not establish production latency or general performance.

## Reproduction

Build each Rust arm with `cargo build --release --locked` in a distinct Cargo target directory. Use the public warm implementation at `09532e0` for one arm. Add the foreground patch for the other. The qualification runner requires macOS, APFS, Python, Node and packaged T3. From this directory, point Python to the adjacent benchmark helpers. Use absolute paths for binaries and scratch.

```sh
PYTHONPATH=..:../holdout:../.. python3 matched.py --warm "$WARM_BIN" --direct "$FOREGROUND_BIN" \
  --t3 "$PACKAGED_T3" --node "$NODE" --scratch "$PRIVATE_SCRATCH" \
  --output "$PRIVATE_SCRATCH/comparison.json" \
  rpc-warm rpc-direct rpc-native cli-direct cli-warm
```

The public JSON replaces the local hostname with the machine family. Source, environment, per-call observations, device counters and physical counts are recorded in [initial results](matched-initial.json) and [reversed results](matched-reversed.json). The recovered foreground code passed 22 native-required Mac tests and 26 native-required Linux tests. The negative controls include a 17 MiB changed-file budget miss.
