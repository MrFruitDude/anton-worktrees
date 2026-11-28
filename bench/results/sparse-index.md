# Btrfs maintenance for sparse worktrees

The worker asks Git for tagged index entries and only queues ordinary tracked files present in the checkout. Older Git can retry without the sparse-index listing option. Git resolves the index, and Btrfs compares the actual bytes before sharing. This change reduces queue work for sparse checkouts.

| Median first pass through two worktrees | RC1 | Sparse-aware worker |
| --- | ---: | ---: |
| SQLite rows | 2,131 | 83 |
| SQLite bytes with a fresh queue | 1,298,432 | 86,016 |
| Files checked | 1,065 | 41 |
| Maintenance CPU | 57.39 ms | 20.70 ms |
| Bytes accepted by Btrfs | 66,526 | 66,526 |

Three matched pairs used sparse indexes, stage-zero files, a local edit and an unresolved path. Two nonsparse pairs produced identical row counts and accepted bytes. In that control median CPU went from 146.50 to 148.43 ms. A separate full-index sparse checkout also reduced the row count to 83. The raw runs include worker output, CPU, wall time and Git-output checksums. SQLite can reuse freed pages in an existing database, so its file size after upgrade can differ from a fresh queue. [Raw measurements](sparse-index.json)
