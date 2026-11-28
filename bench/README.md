# Measurements

These tests use disposable repositories and real native filesystems. Decimal MB and GB refer to allocated disk space. MiB refers to binary payload sizes.

| APFS fixture | Stock Git | Strata | Reduction |
| --- | ---: | ---: | ---: |
| Repo and 40 linked worktrees, including the private seed | 5,086,306,304 B | 376,463,360 B | 13.51× |
| Increment above the starting repo for those same 40 worktrees | 4,846,759,936 B | 136,916,992 B | 35.40× |

One paired run on Apple Silicon. Each branch started at the same commit containing 882 tracked entries and 118,141,186 logical bytes. The test measured dedicated APFS containers after remount, then verified every checkout's content, modes, symlinks, Git state and independent edits. Cold creation of all 40 took 7.60 seconds stock and 7.71 seconds managed. The managed time includes registration and preparing the seed. [Raw APFS results](results/apfs-40.json)

An earlier seed implementation on the same 16-worktree fixture used 367.05 MB against 2.178 GB stock, a 5.93× total reduction. The incremental reduction was 15.18×. This run predates the new stat-cache initialization. [Earlier 16-worktree measurements](results/apfs-16-v1.json)

On Btrfs, 11 ordinary Git checkouts shared 176 MiB of physically distinct tracked extents down to 16 MiB in three runs. The FIEMAP measure covers the tracked file payload and excludes Git objects, filesystem metadata and worker state. This is an 11× extent reduction. [Btrfs trial data](results/btrfs-worker.json)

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
