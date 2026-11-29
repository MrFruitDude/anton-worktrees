# Measurements

These tests use disposable repositories and real native filesystems. Decimal MB and GB refer to allocated disk space. MiB refers to binary payload sizes.

For Anton RC5, compare automatic Linux discovery, device reads and writes, and checkout and thread-open times on packaged T3 nightly `.5452`. [Before and after measurements](discovery-mount/leaf-markers/README.md)

| APFS fixture | Stock Git | Strata | Reduction |
| --- | ---: | ---: | ---: |
| Repo and 40 linked worktrees, including the private seed | 5,086,306,304 B | 376,463,360 B | 13.51× |
| Increment above the starting repo for those same 40 worktrees | 4,846,759,936 B | 136,916,992 B | 35.40× |

One paired run on Apple Silicon. Each branch started at the same commit containing 882 tracked entries and 118,141,186 logical bytes. The test measured dedicated APFS containers after remount, then verified every checkout's content, modes, symlinks, Git state and independent edits. Cold creation of all 40 took 7.69 seconds stock and 7.77 seconds managed. The managed time includes registration and preparing the seed. [Raw APFS results](results/apfs-40.json)

An earlier seed implementation on the same 16-worktree fixture used 367.05 MB against 2.178 GB stock, a 5.93× total reduction. The incremental reduction was 15.18×. This run predates the new stat-cache initialization. [Earlier 16-worktree measurements](results/apfs-16-v1.json)

On Btrfs, 11 ordinary Git checkouts shared 176 MiB of physically distinct tracked extents down to 16 MiB in three runs. The FIEMAP measure covers the tracked file payload and excludes Git objects, filesystem metadata and worker state. This is an 11× extent reduction. [Btrfs trial data](results/btrfs-worker.json)

## Comparison with duperemove

Three alternating Btrfs trials compared Strata with duperemove 0.15.2 on the same 1,408 tracked files. Both reached the same 11× physical payload reduction. Duperemove completed the first pass faster (370 ms vs 925 ms median). Strata completed unchanged follow-up scans faster (5.02 ms vs 39.52 ms median). Both reported zero file payload rereads on those follow-ups. Each tool retained its own on-disk state. [Trial data](results/duperemove.json) · [Benchmark script](dedup_compare.py)

## Packaged T3

Each row shows median milliseconds for five calls per arm. The two synthetic fixtures use 512 files of 128 KiB or 64 files of 4 MiB. All five timed calls in every managed arm used the seed. Each comparison used the same native Git and T3 package on the same host. The JSON records the tested seed revision and individual timings.

| Host | Fixture | Create, stock → seeded | First status, stock → seeded | Open and read 4 KiB, stock → seeded |
| --- | ---: | ---: | ---: | ---: |
| [Linux](results/t3-linux-64m.json) | 64 MiB | 458 → 1773 | 228 → 3 | 0.033 → 0.029 |
| [Linux](results/t3-linux-256m.json) | 256 MiB | 1816 → 1295 | 42 → 3 | 0.035 → 0.027 |
| [MacBook](results/t3-macbook-64m.json) | 64 MiB | 159 → 241 | 117 → 242 | 0.049 → 0.274 |
| [MacBook](results/t3-macbook-256m.json) | 256 MiB | 293 → 245 | 417 → 788 | 0.054 → 0.300 |
| [Mac mini](results/t3-mini-64m.json) | 64 MiB | 450 → 874 | 186 → 72 | 0.066 → 0.061 |
| [Mac mini](results/t3-mini-256m.json) | 256 MiB | 1016 → 1522 | 14 → 15 | 0.065 → 0.061 |

The MacBook used T3 0.1.6. Linux and Mac mini used 0.1.14-nightly.20261127.5345. T3 may itself refresh the index during creation, so compare creation and first status together. These are short local runs with normal page caching and no latency guarantee.

A separate qualification used a traditional post-checkout hook, an enabled worktree-config extension with no per-worktree settings, and an uninitialized submodule. Each packaged server ran the hook once on its cold checkout and once on each of three seeded checkouts. The test verified the hook arguments and the empty submodule directory. [Linux](results/t3-hooks-linux.json) · [MacBook](results/t3-hooks-macbook.json)

## Linux background mode in T3

T3 created 12 worktrees from four related revisions using stock Git. Each revision changed 4 of 128 tracked files. Each worktree also had staged, unstaged and untracked changes. With the main checkout included, unique tracked file extents dropped from 312 MiB to 30.75 MiB (10.15×). Seven bounded background passes did the sharing in 0.43 seconds total including the final idle check. The test compared every tree and index before and after and verified 25 open file descriptors. The denominator excludes Git objects, filesystem metadata, untracked files and the worker database. [Raw data](results/t3-linux-background.json) · [Reproduce the background test](t3_background.py)

## Reproduce

On macOS, the footprint benchmark creates and removes private sparse APFS disk images. On Linux, choose a directory on Btrfs for the worker benchmark.

```sh
python3 bench/footprint_mac.py --worktrees 40 --rounds 1
python3 linux_bench.py --parent /path/on/btrfs --rounds 3
python3 -m unittest -v test_seed test_dispatch
```

The packaged T3 benchmark runs a local server with a disposable profile and repository. It calls the actual worktree creation and removal RPCs, verifies every tracked byte, checks independent edits, tests refusal to remove a dirty worktree, and verifies forced removal. It uses Node with native WebSocket support. Each arm creates a first setup checkout followed by five measured checkouts. Timings include RPC client startup. The file-open measurement reads the first 4 KiB of one checked-out file with normal OS caching. This does not simulate cold storage or an entire application build.

```sh
python3 bench/t3_rpc.py --t3 /absolute/path/to/t3 \
  --git /usr/bin/git --shim "$HOME/.local/share/strata-worktrees/bin" \
  --scratch /path/on/test/filesystem --output trial.json \
  --files 512 --bytes 131072 --rounds 5
```

[Upstream T3 Git driver suite and focused seed-hit test](T3-DRIVER.md)
