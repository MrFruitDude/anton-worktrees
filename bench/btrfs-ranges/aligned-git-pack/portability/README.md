# Standard Git pack acceptance on macOS

Homebrew Git 2.52.0 on an Apple Silicon Mac mini accepted the Linux-generated aligned pack in eight trials across two series. Across both routes, Git preserved all 10 SHA-1 object IDs and asset bytes through strict indexing, full strict fsck, checkout, linked worktree creation, a tracked edit and restore, and repack. The mixed fixture contained two revisions, two independent incompressible 8 MiB assets, text, a symlink and an executable. [Initial series](initial.json) · [Recompression series](results.json)

In each series four pairs reversed the route order. Stock uses one native `git pack-objects --all --stdout` pack with Git's default compression and delta settings. The research route installs the aligned blob pack plus a native pack for the remaining objects. The stock blob-only control was 16,782,388 bytes. For the same two blobs the aligned pack was 17,899,544 bytes, an increase of 6.66%. Across the complete repository the initial stock and aligned-route pack totals were 16,783,362 and 17,900,550 bytes. Their index totals were 1,352 and 2,424 bytes.

| Operation, first series | Stock wall / CPU | Aligned wall / CPU |
| --- | ---: | ---: |
| Read both assets with `cat-file --batch` | 12.67 / 10.21 ms | 13.98 / 11.53 ms |
| Strict index and verify | 274 / 218 ms | 304 / 247 ms |
| Full strict fsck | 110 / 105 ms | 114 / 108 ms |
| Main checkout | 35.8 / 20.6 ms | 24.4 / 21.6 ms |
| Linked worktree checkout | 35.5 / 27.9 ms | 32.3 / 28.5 ms |
| Default repack | 76.0 / 60.3 ms | 86.0 / 63.1 ms |

Read medians cover 12 invocations per arm within each series. Other medians cover four. The second series added forced recompression after each default repack. Its asset read medians were 13.83 / 10.91 ms stock and 24.99 / 18.23 ms aligned. The matched wall overhead in that series ranged from a 4.69 ms saving to a 16.92 ms slowdown. Both series used natural page caches and timed native Git child CPU. Installation wall time includes pack verification and checksum readback. Treat latency as a small-host observation.

Default `git repack -ad` left the aligned route's pack 1,117,156 bytes larger than stock. Forced recompression with `git repack -ad -F` produced identical 16,783,326-byte packs in both routes, down to the pack SHA-256. Full strict fsck passed afterward. The result concerns native Git behavior and logical pack sizes on APFS.

## Reproduce

Build the [research producer](../src/main.rs). Generate the synthetic fixture with the producer and transfer only `aligned.pack` and `manifest.json` from the output directory to disposable APFS scratch. On the Mac, the runner regenerates the exact fixture and creates the stock pack using the specified native Git.

```sh
python3 run.py prepare --output "$ARTIFACTS" --producer "$PRODUCER"
python3 run.py verify --artifacts "$ARTIFACTS" --scratch "$SCRATCH" \
  --git /opt/homebrew/bin/git --output "$SCRATCH/results.json"
```

Use `--default-repack-only` on the verify command to reproduce the initial series.
