# Sharing the worker’s Git index records

In an offline SQLite model, storing one manifest per distinct set of eligible index entries reduced the worker database from 1,585,152 to **61,440 bytes** across 13 matching worktrees. With eight distinct manifests, using the first manifest as a zstd dictionary reduced the database from 1,368,064 to **69,632 bytes**. The respective ratios are **25.8× and 19.6× for the database**. The experiment left every worktree untouched. [Raw observations](results.json)

| Database bytes | 13 matching roots | 13 roots with 8 distinct manifests |
| --- | ---: | ---: |
| V5, one row per file and root | 1,585,152 | 1,368,064 |
| Shared SQLite entry rows | 237,568 | 729,088 |
| Shared packed manifests | 98,304 | 450,560 |
| Independent zstd frames | 61,440 | 225,280 |
| Zstd with first manifest as dictionary | 61,440 | 69,632 |

Each manifest records the pathname bytes, regular-file mode and raw Git object ID. Roots with equal entries refer to a single manifest. Grouping compares entries exactly within fingerprint buckets. The first manifest is independently compressed and subsequent distinct manifests can use its decoded bytes as a dictionary. The model checked each decoded fingerprint and compared all expanded rows and their per-path donor ordering against V5. Forced fingerprint collisions stayed distinct.

Each case used the same public commit, one source and twelve native sparse worktrees. The divergent case varied sparse cones, staged content, executable mode, conflict entries, intent-to-add and a name containing a newline and tab. V5’s eligible view includes the empty-blob row for an intent-to-add path and omits nonzero conflict stages. The differential checks preserved both behaviors.

Reconstructing all rows from the dictionary database took 3.9 ms CPU for 10,413 entries and 11.5 ms for 8,860 entries in one Python run. The measurements model a drained queue with no pending file operations. Implementing indexed donor lookup, per-file progress during partial work, interruption recovery and manifest cleanup would add costs. The raw Git index and working files remain in their native format. [Existing Rust worker measurements](../README.md)

To reproduce on Linux Btrfs, use Python 3.14 with SQLite and zstd, a private directory and an offline copy of the public T3 Git catalog.

```sh
GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL=file python3 bench/binary-object-keys/manifests/model.py \
  --repository "$CATALOG" --revision c48413adf9ccba9aace252012155bdc8e99b9e5a \
  --scratch "$SCRATCH" --output "$RESULT"
```
