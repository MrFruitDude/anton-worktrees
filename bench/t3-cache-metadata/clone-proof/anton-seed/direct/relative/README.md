# APFS checkout through an open parent directory

Anton spent 199 to 219 ms restoring flags and timestamps on a warm checkout of the public T3 source tree. This experiment replaced full-path lookups with Darwin's `setattrlistat`. It uses the parent directory that Anton already holds open and borrows each filename from the kernel's directory listing. Each entry still receives one metadata update. [Earlier phase timings](../phases.md) · [Rust and fault-injection patch](relative.patch)

![Standalone and packaged checkout medians on two Macs](checkout.png)

| Median, milliseconds | Mac mini full path | Mac mini relative | MacBook full path | MacBook relative |
|---|---:|---:|---:|---:|
| Metadata pass | 218.0 | 205.3 | 195.4 | 182.9 |
| Standalone checkout | 314.1 | 304.3 | 287.5 | 274.9 |
| Standalone checkout plus first status | 1,566.7 | 1,557.1 | 1,361.1 | 1,347.6 |
| Packaged T3 checkout | 569 | 583 | 521 | 520 |
| Packaged checkout plus first status | 602 | 617 | 552 | 551 |

The metadata phase was faster in all 12 matched blocks. Full-path and relative checkout traded places between paired T3 profiles on both hosts. The six warm native T3 checkouts per host had medians of 276 ms on the mini and 237 ms on the MacBook. Stock standalone Git created the worktree in 666 and 598 ms and completed creation plus first status in 1,239 and 851 ms. The public source fixture has 6,001 regular files and 114,354,961 logical bytes. The timing and edit profiles used ordinary host volumes. [Mini CLI](mini.json) · [MacBook CLI](macbook.json) · [Mini T3](mini-rpc.json) · [MacBook T3](macbook-rpc.json)

## Does T3 do the same work?

Claude Opus 5.5 proposed measuring every file against both its checkout request and the cache that supplied it. We recorded wall-clock bounds around the packaged RPC and read modification times in nanoseconds after it returned. Each route got one fresh profile per Mac, one cold create and three repeats.

* On all six native T3 repeat hits, every file kept its cache payload's exact mtime. All **36,006** of these file observations predated the request.
* In all six Anton repeats, every file had an mtime inside its request. All **48,008** stock Git file observations across the eight stock checkouts also landed within their request.
* The first checkout on every route had fresh mtimes. All 24 worktrees passed content, branch, clean-status and independent-edit checks.

T3's native cache delivers different modification times. Native Git and Anton both detect the immediate, same-size edits in the standalone controls. An earlier packaged study found cases where native T3 reported a restored-mtime edit as clean. The timestamp observations establish the difference in behavior. The portion of the RPC gap attributable to mtime remains unmeasured. [Mini file counts](mini-times-record.jsonl) · [MacBook file counts](macbook-times-record.jsonl) · [Mini RPC controls](mini-times.json) · [MacBook RPC controls](macbook-times.json) · [Earlier T3 edit controls](../../../../README.md)

## Device traffic and correctness

Each figure below is the mean of two independent APFS image trials per arm, in reversed order. Each profile created four worktrees. Counters include setup, cache, checkouts and verification. CPU includes the runner and the children it waited for. Device traffic includes filesystem metadata. Physical SSD traffic was outside the measurement.

| Route | Retained MiB | Read MiB | Written MiB | Read ops | Write ops | Counted CPU s |
|---|---:|---:|---:|---:|---:|---:|
| Mini, full path | 303.72 | 589.68 | 470.43 | 27,060.5 | 22,267.5 | 33.30 |
| Mini, relative | 303.82 | 588.90 | 468.19 | 27,054 | 22,296 | 30.68 |
| MacBook, full path | 305.89 | 588.35 | 478.76 | 27,040 | 23,001.5 | 26.60 |
| MacBook, relative | 306.05 | 588.33 | 478.61 | 27,036 | 22,963 | 22.92 |

The relative route retained slightly more space on both images. It used less counted CPU in these trials. The timing and device results support keeping this version experimental. [Mini devices](mini-device.json) · [MacBook devices](macbook-device.json)

All 31 native tests passed on each host, including the separate fixture-dependent test using an actual APFS compressed resource fork. [Per-host test receipts](native-tests.json) Fault injection forced both a directory enumeration error and a relative attribute-write error and checked that native Git completed each checkout once. In a separate fixture we checked fresh birth, modification and access times, modes and mutable flags on seven entries, including the worktree root, a directory, an executable, a name with a newline and Unicode, an external symlink and a dangling link. The external target's inode, times, flags and mode stayed intact. Stock Git and Anton each detected all tested edits under default settings and two later stat-setting overrides. Packaged T3 with the candidate also detected all six edits across both Macs. [Mini filesystem controls](mini-controls.json) · [MacBook filesystem controls](macbook-controls.json) · [Mini packaged edits](mini-edits.json) · [MacBook packaged edits](macbook-edits.json)

## Could the kernel do this in a single clone?

On both Macs we copied the same 128 KiB immutable executable with seven combinations of `clonefile`, `copyfile` and `fcopyfile`. Every successful result matched the source bytes. Directory cloning and both pathname copyfile clone modes shared the APFS clone ID and inherited the immutable flag and old timestamps. Data-only copies were fresh and mutable, with different clone IDs. On an existing destination descriptor even the best-effort clone flag produced a copy, and forcing a clone failed. These tested calls yielded no one-step replacement for metadata restoration. [Mini observations](mini-flags.json) · [MacBook observations](macbook-flags.json) · [Probe](copy_flags.py) · [Apple copyfile documentation](https://github.com/apple-oss-distributions/copyfile/blob/main/copyfile.3)

## What does each metadata update cost?

We tested Opus's second hypothesis on private APFS images. Six balanced three-arm blocks per Mac walked the same 6,001 files and 400 directories. Each arm used the same Rust directory traversal and parent-relative syscall. The flags-only and combined arms cloned Anton-style immutable source trees. The times-only arm cloned an unsealed private source. Every arm checked the input flags and mtimes before timing. After timing, it checked the output flags, expected timestamps and file manifest. The timer covered the directory walk and metadata writes.

| Median wall time | Both flags and times | Times only, unsealed source | Flags only, sealed source |
|---|---:|---:|---:|
| Mac mini | 174.9 ms | 128.4 ms | 175.0 ms |
| MacBook Pro | 160.0 ms | 118.4 ms | 163.5 ms |

The times-only route saved **46.5 and 41.6 ms**, below the proposed 100 ms threshold on both hosts. Flags alone cost about as much as the combined call here. Changing one attribute and the source's sealing policy together cannot isolate the kernel cost of that attribute. An unsealed source also requires a new proof that a modified seed cannot publish incorrect bytes. No product behavior changed. [Mini blocks](attribute-cost/mini-cost.json) · [MacBook blocks](attribute-cost/macbook-cost.json)

## Reproduce

Use two private checkouts of tag `v0.3.0-alpha.4`. Apply the [same phase timers](../alpha4-phases.patch) to both using `patch -p1`, then apply [relative.patch](relative.patch) to one and build both with `cargo build --release --locked`. Run [run.py](run.py) with `--absolute`, `--relative`, `--bundle` and `--output`. It runs all six orderings of the three arms, retains first-status costs, and verifies every file on each checkout. Run [controls.py](controls.py) with `--anton` and `--output`.

For the [packaged RPC harness](../README.md#reproduce), supply the two locally built binaries as `--rebuilt-anton` and `--parallel-anton`. Here the harness names `rebuilt` and `parallel` identify the full-path and parent-relative binaries. Both run one metadata worker. Use `--orders 'parallel,rebuilt,builtin;builtin,rebuilt,parallel'` for timing, `--immediate-edit --orders parallel` for the separate edit profile and `--apfs-device --orders 'parallel,rebuilt;rebuilt,parallel'` for the image series. For mtime observations, copy [times_probe.py](times_probe.py) into the harness build directory and run it once with that directory as its argument. Set `ANTON_TIMES_RECORD` to a fresh output path and use `--orders stock,builtin,parallel`. [Chart source](chart.py)

For the image study, pass a fresh scratch project with the relative patch applied to [attribute-cost/build.py](attribute-cost/build.py). The [driver](attribute-cost/run.py) accepts `--fixture` for the pinned source checkout, `--tool` for `target/release/measure`, and `--output` for its JSON. It creates and detaches its own APFS image. [Rust measurement program](attribute-cost/measure.rs)
