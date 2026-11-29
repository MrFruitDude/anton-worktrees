# Native Git index v2 versus v4

The public T3 fixture contains 6,001 stage-zero entries at fixture tree
`b9fd7825cf27b09c946322d8f54d52884813154b`. Git v4 encodes paths relative to
the previous entry and removes entry padding. The index still carries the staged
object IDs, modes and stat data. [Git index format](https://git-scm.com/docs/gitformat-index)

## Measured results

| Per index | v2 | v4 |
| --- | ---: | ---: |
| Logical size | 729,804–729,826 B | 481,960–481,982 B |
| `st_blocks × 512`, no compression | 733,184 B | 483,328 B |
| Indexes with encoded extents after a normal zstd-policy write | 12/12 | 0/12 |
| Indexes with encoded extents after explicit zstd defrag | 12/12 | 12/12 |

V4 saved 247,822–247,866 logical bytes per index (34.0%). It saved 249,856 bytes
of file data allocation per index with compression disabled. Under zstd,
`st_blocks` gave the same counts even when FIEMAP confirmed encoded extents.
These counters leave the physical compressed byte savings unmeasured. All
measured extents were unshared. These figures cover only index files. They
exclude Git objects, working files, filesystem metadata and device traffic.
[Raw observations](results.json) · [Linux FIEMAP definitions](https://docs.kernel.org/filesystems/fiemap.html)

Warm `ls-files --stage -z` took 3.96 → 4.17 ms at the median with compression
disabled and 3.97 → 4.02 ms under zstd. Clean status took 12.92 → 13.37 ms and
11.94 → 11.92 ms, respectively. Each median pools 36 calls across four pairs.
Pair-level elapsed times varied, and the measurements show no consistent v4
speedup. They include process startup and stdout capture. Cold-device read
latency remains unmeasured.

## Method

Four paired runs per Btrfs policy with Git 2.56.0 on x86-64 Linux. Each pair used
a fresh primary checkout and two named linked worktrees. Both versions ran on
the same files in each pair.
Order alternated twice each way, and policy order alternated by block. Native Git
wrote each index, with split index, fsmonitor and untracked cache disabled and the
index hash enabled. Both arms verified inode replacement before timing. Each
readback checked the size, header version, entry count and checksum.
`ls-files --stage -z` returned byte-identical paths, modes, object
IDs and stages. Each worktree also passed clean, dirty, staged and restored status
checks. Initial worktree creation and the post-restore index preserved the
configured version.

The host mount used `compress=zstd:3`. Each new pair inherited a directory
compression property of `none` or `zstd`. Each index was fsynced before stat and
FIEMAP. The zstd-policy indexes were also checked after a separate explicit
`btrfs filesystem defragment -czstd -f`. [Btrfs compression](https://btrfs.readthedocs.io/en/latest/Compression.html)

## T3 .5413 compatibility

The parser extracted from the distributed `v0.1.14-nightly.20261128.5413`
JavaScript returned 6,001 entries for every v2 index and `null` for every v4
index. Its callers require parsed offsets to refresh stat fields. The cache
builder explicitly invokes Git with `index.version=2`. A v4 private seed would
be rejected by the built-in cache and the create caller would use stock Git
checkout. This last behavior is traced from the packaged source. The test called
the parser directly and measured Git commands, without booting T3.

## Reproduction

Run on Linux with Git, Python, Node, Btrfs tools, `filefrag`, `lsattr` and an
existing writable Btrfs scratch directory. Use the pinned public 6,001-file Git
bundle and the `binMain.mjs` extracted from the distributed .5413 Node SEA.

```sh
python compare.py --fixture-bundle /path/to/source.bundle \
  --t3-js /path/to/binMain.mjs --scratch /path/on/btrfs --output results.json
```
