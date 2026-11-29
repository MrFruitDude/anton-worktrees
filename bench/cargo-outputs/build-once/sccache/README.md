# Two-worktree Cargo comparison with Mozilla sccache

Stock Cargo took 449–455 ms for the second worktree. Default sccache
took 175–176 ms with one verified Rust cache hit per run. The private
dependency seed took 96–97 ms including the second clone. Only the tested
Cargo 1.100.1 fixture and local cache settings are covered.

| Pair order | Arm | First build | Second build | Both builds, including seed setup |
| --- | --- | ---: | ---: | ---: |
| Stock → sccache → seed | Stock | 458.62 ms | 448.81 ms | 907.43 ms |
| | sccache | 754.12 ms | 176.24 ms | 930.36 ms |
| | Dependency seed | 94.91 ms | 94.03 ms | 604.53 ms |
| Seed → sccache → stock | Stock | 474.84 ms | 454.57 ms | 929.41 ms |
| | sccache | 720.27 ms | 175.11 ms | 895.38 ms |
| | Dependency seed | 95.74 ms | 94.78 ms | 704.32 ms |

The seed totals include its dependency-only build (397.11 / 436.21 ms)
and both reflink copies. The second clone cost 1.73 / 1.72 ms. The sccache
totals include the first cold-cache build and second warm-cache build.
Daemon startup was outside the timer. With only two worktrees, sccache
beat the stock total in one pair and took longer in the other.

The runner imports the unchanged parent fixture. Each arm starts two
fresh Git worktrees on Btrfs with separate targets and the same offline
`memchr 2.8.3` registry input. The seed copies only the compiled dependency
and its Cargo intermediates. Its memchr artifacts pass checksum parity,
keep distinct inodes, and register as fresh in both worktrees.

The sccache arms use the official Mozilla v0.20.1 x86_64 musl binary, a
fresh private disk cache and a uniquely named abstract Unix socket. Default
Cargo incremental settings were retained and `SCCACHE_BASEDIRS` was unset.
Each cold build registered one Rust cache miss and one write. Each warm build
added one Rust hit without adding a miss. Both private daemons were stopped
and their caches removed. [Mozilla sccache v0.20.1 configuration](https://github.com/mozilla/sccache/tree/v0.20.1#usage)

The timed Cargo process and its reaped children have separate CPU and output
block counters in the raw data. The sccache daemon and its waited children
used 640 / 640 ms CPU and wrote 7,958,528 / 7,974,912 bytes in the cold builds.
In the warm builds the daemon tree used 70 / 80 ms CPU and wrote 4,153,344
bytes in each. Linux procfs accounting uses 10 ms CPU ticks on this host.
These counters describe process activity rather than physical device I/O.

Concurrent edits produced distinct expected output from both worktrees.
Cleaning A left B runnable, and B's next build reported all units fresh.
The runner retained two setup attempts. The first hit the startup Unix
socket path limit, which was addressed with a short disposable temporary
directory. The second saw a compiler error whose JSON diagnostic the parent
fixture did not capture. Both measured sccache arms completed after adding
failure-output capture.

[Raw measurements](results.json) · [Verified summary](summary.json) ·
[Runner](run.py) · [Verifier](verify.py)

## Reproduce

Set `CARGO` to the standalone Cargo 1.100.1 binary and `REGISTRY_HOME` to
a Cargo home with the downloaded memchr 2.8.3 registry archive. Download the pinned binary from the [Mozilla release](https://github.com/mozilla/sccache/releases/tag/v0.20.1) and extract it into the comparison directory. The raw results omit the temporary cache directory name.

```sh
sccache=sccache-v0.20.1-x86_64-unknown-linux-musl
python3 -B run.py --cargo "$CARGO" --registry "$REGISTRY_HOME" --sccache "$sccache/sccache" --archive "$sccache.tar.gz" --output results-new.json
python3 -B verify.py results-new.json
```
