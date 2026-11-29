# Cost of closing an idle generation

The full close of a 77,833,562-byte archive rechecked its payload even when twelve mounted worktrees had made no changes. A verified generation can keep the same checkpoint and writable layers after checking its empty roots, the protected store and layer leases, small sidecars, and the identity of the previously hashed archive. Every mount still checks the complete archive.

| Backing archive pages | Full verification | Idle check | Process-charged disk reads, full / idle |
|---|---:|---:|---:|
| Evicted before each command | 531.61 ms | 3.52 ms | 77,836,288 B / 0 B |
| Resident before each command | 484.32 ms | 3.48 ms | 0 B / 0 B |

Medians are from four alternating Linux ext4 pairs per condition. The comparison used the published alpha.3 binary and the source-built candidate identified in the raw results. Page residency was checked before each command. These counters describe disk I/O charged to the command by Linux. Host SSD traffic was outside the measurement. Both arms recovered a previous peer edit and kept the same current generation. [Raw samples](result.json)

Receipts produced by an older tool, changed inputs, a new file, an empty new directory and a directory metadata change took the ordinary path. A held lease or an active overlay deferred the close. A modified archive with its old size and mtime was rejected, as were a damaged checkpoint or metadata sidecar with its original trailer. [Controls and runner](verify.py)

In four separate pairs with a supported 396,834-byte copy-up, median close time was 453.56 ms with the original path and 459.38 ms with the refined candidate. Median child CPU was 375.76 and 372.83 ms. Both paths reopened the new and older edits. Sparse copy-ups stayed native. These timings cover one fixture on a shared host. [Non-idle results](change-study.json) · [Non-idle runner](check_changes.py)

## Reproduction

Provide a verified copy of the recorded archive, a baseline and a candidate. The harness uses disposable copies and private namespaces, and never evicts the original archive.

```sh
python3 -B verify.py --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --archive "$ARCHIVE" --mount "$MOUNT" --writer "$WRITER" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```
