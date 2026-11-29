# Retain OverlayFS path changes across a checkpoint

A detached ext4 upper clone kept creates, deletions, renames, symlinks, hardlinks, private modes and xattrs while the checkpoint carried one resized regular file. The probe compared 19 ordinary paths across two Git worktrees and replayed three actual one-sided Cargo entries, one delete, one rename, and one create. [Raw result](result.json)

| File-reported ext4 allocation | Bytes |
|---|---:|
| Original upper | 3,137,536 |
| Candidate upper, retained namespace and metadata | 1,036,288 |
| Base archive shared by both generations | 2,433,024 |
| Checkpoint added by candidate | 4,096 |

The 166-byte checkpoint replaced 2,101,248 file-allocated bytes. The retained upper includes 1,007,616 bytes in non-directory entries and 28,672 in directories. The probe sums `st_blocks`, counts each hardlink inode once, and reports work directories separately. These measurements exclude filesystem-wide inode and journal overhead. Keeping the old generation for rollback also keeps its storage. A second run reproduced the two allocation totals and both archive and checkpoint hashes.

## What was verified

1. The old generation was unmounted normally. An open read-only or read-write FD returned a busy unmount until closed.
2. GNU `cp -a` cloned the detached uppers on ext4. The probe compared path types, bytes, owner, group, mode, mtime, xattrs and regular hardlink groups. All four whiteouts remained character devices with device number `0:0`. Two whiteout entries had link count three in the old layer and two in the clone, which has fresh work directories. All four masks and the recreated opaque directory worked through ordinary mounted paths.
3. The packer refused the full upper and emitted no sidecar. The probe staged only the verified content-only file and checked its size, digest, mode and ownership directly through the new checkpoint lower before removing the duplicate in the detached candidate upper.
4. The hybrid retained the unsupported entries byte-for-byte with their tested metadata. The probe verified native Git clean, modified and restored status, reopened the candidate after a private write, then remounted the old generation and recovered its original paths and metadata. All mounts closed with zero observed decoder errors.

## Metadata boundary

The compacted file's mode remained `0644`, but its original mtime became zero in the FUSE view. The checkpoint lower returned unsupported for xattr listing. The strict control left that file in the cloned upper and matched the entire old view, including mtime, while still using the new checkpoint lower. A workflow that requires original timestamps must keep such files in the upper until the archive can represent them. The probe verified mtime and the listed metadata. Copying can change inode identity, atime and ctime.

This was a quiescent, offline trial with a known kernel, ext4 and a disposable clone. It does not qualify automatic writer draining, atomic activation, crash recovery, other filesystems or untested native entry types. A clone that fails the detached inventory or ordinary view check should be discarded while the old generation remains available.

## Reproduction

Use Linux with unprivileged user and mount namespaces, FUSE, OverlayFS, GNU `cp`, Git, Python 3.11+, and a disposable ext4 scratch directory. A short scratch path leaves room for the Unix telemetry socket. Use the pinned private Cargo inventory and the build instructions in the [resize benchmark](../recorded-resizes/README.md).

```sh
python3 -B probe.py \
  --inventory "$PINNED_INVENTORY" --base-packer "$V5_PACKER" \
  --base-mount "$V5_MOUNT" --tool "$CHECKPOINT_PACKER" \
  --mount-binary "$CHECKPOINT_MOUNT" \
  --scratch "$SCRATCH" --output "$SCRATCH/path-change-result.json"
```
