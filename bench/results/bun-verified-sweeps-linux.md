# Btrfs Bun rescan

Compared `8cad4ff` and `7084d89` on Linux 7.2 and Btrfs. Eight alternating pairs used private, synthetic files under the Bun layout. The fixture writes independent zstd-compressed copies and also creates a mismatched pair of slices with identical encoded FIEMAP tuples.

| Observed | Baseline | Candidate |
|---|---:|---:|
| First sweep submitted bytes | 8,519,680 | 8,519,680 |
| First sweep accepted bytes | 8,454,144 | 8,454,144 |
| Warm sweep submitted bytes | 8,519,680 | 65,536 |
| Warm sweep accepted bytes | 8,454,144 | 0 |
| Warm sweep memo-skipped bytes | 0 | 8,454,144 |
| Warm median process CPU | 12.73 ms | 9.79 ms |
| First and warm median combined CPU | 25.59 ms | 22.72 ms |
| SQLite after either sweep | 72 KiB | 80 KiB |

Warm CPU fell in all eight pairs, and combined CPU fell in seven. Warm wall medians were 33.94 ms and 32.17 ms, with six paired wins. The candidate's first sweep performed ten dedupe ioctls. Its warm sweep performed one for the mismatched slices. The unencoded shared fixture kept using the existing mapped-shared path.

Defragmenting one 1 MiB file changed its encoded map while preserving ctime. The next sweep submitted that file and the mismatched slices, re-sharing the 1 MiB file. A separate native snapshot probe found that a new subvolume could preserve encoded maps, inode numbers and timestamps while changing the device identity. Copying its file back by reflink preserved the encoded map and changed the file identity. These changes bypass the memo. Memo hits contribute zero accepted bytes. Accepted bytes measure kernel comparisons. Actual storage reclaimed requires a physical allocation measurement.

A same-size edit with restored mtime retained identical encoded FIEMAP tuples and changed ctime. The kernel rejected it and preserved the edited bytes. An atomic replacement with equal bytes was compared and shared again. Expired and prior-boot records missed. Nine memo rows used two SQLite pages. At the simulated 8,192-row cap the entire database occupied 1,064,960 bytes.

The harness advances the sweep scheduler so the first and warm measurements run back to back. Process CPU includes child processes.

```sh
python3 tests/bun_verified_maintain.py --binary "$candidate" --baseline "$baseline" \
  --parent "$btrfs_scratch" --timed-only --pairs 8
```

Run without `--timed-only` and add `--defrag` for the mutation, expiration and cap checks.
