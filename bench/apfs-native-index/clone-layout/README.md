# Cloning a populated T3 checkout directory

Eight balanced blocks on MacBook APFS cloned exactly the 6,001 tracked files at public fixture tree b9fd7825cf27b09c946322d8f54d52884813154b. The destination already contained a private marker in place of Git's worktree registration file. Every run included enumeration, required directory creation, native clone calls and any final moves. Hashes, file modes, BSD flags, symlink targets and the marker were checked after timing.

| Clone method | Median |
| --- | ---: |
| T3's serial top-level clone strategy | 48.2 ms |
| Up to four concurrent top-level clones | 48.0 ms |
| Four concurrent clones below the top-level directories | 51.4 ms |
| Clone the whole directory to a sibling, then move its children into the destination | 48.0 ms |

Recreating parent directories in the third method dropped a directory xattr in a separate canary. All methods preserved its dangling symlink. This fixture provides no substantial gain from changing clone granularity. Timings cover the filesystem operation inside checkout. They exclude cache validation, Git registration, status and T3 RPC. An earlier exploratory run included the private .git directory and does not contribute to the table. [Raw samples and canaries](frontier-holdout.json) · [Native runner](frontier.py)
