# Single full-source-pass indexed archive and metadata

Scratch Linux experiment from frozen source commit `72f51110314127c23cc1b76b9b678b976b01a0a4`. This follow-up is outside the tagged checkpoint alpha.2 release.

The prototype adds `create-indexed-pair INVENTORY NEW_DIRECTORY` to a disposable build of the indexed archive writer. The writer keeps its small dictionary-training samples. For each full payload read, the prototype checks source type, ownership, ordinary permission bits, link count and xattrs on the same file descriptor used to read the bytes. It checks the descriptor's state again after the read. The unchanged writer verifies the full payload SHA-256 against the inventory. Before publication, the prototype reopens paths for attribute-only validation and binds the sidecar to a SHA-256 of the compressed archive it wrote. No second full read of the original artifact payloads is required.

It prepares a mode-0700 directory with a mode-0600 archive and metadata file, syncs both files and the staged directory, and publishes both names in one no-replace directory rename on the same filesystem. The destination must be new and outside the source worktrees, under a caller-controlled parent that permits the normal no-replace rename and directory fsync. A failure before the rename removes temporary outputs. A parent fsync error after the rename leaves a complete visible pair whose durability could not be confirmed. This is a quiescent-tree operation. Attribute revalidation does not provide a filesystem snapshot or lock out concurrent writers.

## Measured result

The fixture comprised four real Cargo artifacts totaling 21,441,840 bytes, copied without atime changes from the private inventory into two disposable Git worktrees. All four runs emitted an identical 3,745,694-byte archive and 228-byte ANTMETA1 sidecar. The existing archive reader independently verified all four entries. Source inode, mode, ownership, size, link count, atime, mtime and ctime matched before and after each run. Git statuses remained clean.

| Two counterbalanced pairs | Separate archive and capture | Combined command |
| --- | ---: | ---: |
| Read-family calls per pair arm | 669 | 558 |
| Bytes returned by read-family calls | 46,883,297 | 25,270,171 |
| Median process CPU | 6.417 s | 6.326 s |
| Median wall time | 6.465 s | 6.382 s |

The combined command returned 21,613,126 fewer bytes through read-family calls in both pairs, a 46.1% reduction. These are userspace read-family bytes. The counters include cached reads, dictionary samples, generated archive reads and process startup. The kernel charged zero physical read bytes to every measured process in the tracked run, so the 46.1% figure describes userspace I/O. The runner left device caches in their normal state.

CPU was 0.079 s and 0.102 s lower in the tracked pairs. Wall time was 0.071 s and 0.096 s lower. An earlier scratch run on the same corpus and binaries reproduced the userspace read totals, with wall time 0.216 s and 3.663 s higher. These shared-host samples establish removal of the redundant source pass. They do not establish a repeatable end-to-end latency benefit.

Ten negative controls rejected a stale inventory hash, an in-read mode change, hardlinks, symlinks, aliased source roots, custom xattrs, special mode bits, a destination inside the source, and pre-existing or mid-capture destination collisions. Each rejected case cleaned its staging directory. Both collision controls preserved the competing destination.

## Reproduce

Build the frozen `crates/anton-archive` checkout and a second copy with the [scratch patch](single-pass.patch), using the same Zstd version. Supply the current checkpoint capture binary and the private mixed inventory to select four real Cargo files. The runner uses two disposable Git worktrees with those files and mutates only isolated control copies. It needs Linux, Git, a C compiler and disposable scratch storage.

```sh
python3 -B verify.py --inventory "$INVENTORY" --baseline "$BASELINE_ARCHIVE_TOOL" \
  --combined "$COMBINED_ARCHIVE_TOOL" --checkpoint "$CHECKPOINT_TOOL" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```

[Runner](verify.py) · [Raw evidence](result.json)
