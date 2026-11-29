# Recorded Rust artifact replacements

One matched Linux Btrfs trial used 1,480 recorded Rust build files across 12 Git worktrees. Both arms contained the same 101 replacements taken from the recorded bytes of another worktree. The replacements covered 270,195,217 logical bytes. The experimental V5 archive and checkpoint reduced occupied filesystem space from **850,739,200 to 76,292,096 bytes (11.15×)**.

| Arm | Occupied bytes | Verified artifact hashes | Clean Git statuses |
|---|---:|---:|---:|
| Native worktrees | 850,739,200 | 1,480 | 12 |
| Archive, checkpoint, and writable layers | 76,292,096 | 1,480 | 12 |

Both images included the Git repository and worktree metadata. The checkpoint image included the 77,833,562-byte V5 archive, the 123,120-byte checkpoint, and all 12 overlay upper and work directories. The upper directories contained zero regular files after verification through the mounted paths. The FUSE decoder reported zero errors. Both images used the same offline 5 GiB Btrfs settings with single data, duplicate metadata, and Zstandard level 3. The occupied byte counts include duplicated metadata. Temporary native staging was removed after creating the checkpoint and before sizing. This measures retained space after checkpointing. The released worker was outside this comparison.

Across 66 tree pairs there were 371 changed equal-length, 594 resized, and 4,126 one-sided path occurrences. The trial selected the first eligible recorded replacement for each destination tree and path, yielding 101 unique destinations. Resized and one-sided occurrences were excluded. The counts describe pairwise occurrences, so the same artifact can contribute more than once.

See [mounted result](mount-result.json), [selection and restore result](selection.json), and the [checkpoint implementation](../upper-checkpoint/README.md).

## Reproduction

From this directory, run the command below on Linux with unprivileged user, mount, and network namespaces, FUSE, OverlayFS, Git, Python 3.11+, and Btrfs tools. Supply the pinned source inventory with readable absolute worktree roots and the matching V5 base. The inventory and archive digests and the exact tested binary digests appear in [mount-result.json](mount-result.json). The underlying corpus and its source roots are needed to replay the trial. Use a writable scratch directory with room for disposable worktrees and two sparse images.

```sh
python3 mount_compare.py \
  --capacity-harness ../capacity/compare.py \
  --tool "$CHECKPOINT_TOOL" --mount-binary "$CHECKPOINT_MOUNT" \
  --archive "$V5_BASE" --inventory "$PINNED_INVENTORY" \
  --scratch "$SCRATCH" --output "$SCRATCH/recorded-mount-result.json"
```
