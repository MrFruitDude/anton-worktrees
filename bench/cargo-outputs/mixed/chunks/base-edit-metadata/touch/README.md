# Checkpointing mode and mtime edits

Two private OverlayFS worktrees used a six-file Cargo archive and its captured base metadata. Two `.rlib` files received mode changes with their original mtimes preserved. Two `.rmeta` files received distinct nanosecond mtime changes with their original modes preserved. All four files kept their original lengths and SHA-256 digests. The other two artifacts served as unchanged controls.

OverlayFS copied all four edited files into the native uppers. After unmount, the native files matched the merged files' modes, mapped owner and group, nanosecond mtimes, lengths and SHA-256 hashes. The V4 checkpoint kept the four edited attribute records and four base ranges. It stored zero literal bytes and used no peer references.

## Ext4 allocation

| Stage | Logical file bytes | Allocated file bytes |
| --- | ---: | ---: |
| Initial private uppers | 0 | 0 |
| Four native copy-ups | 16,910,022 | 16,916,480 |
| V4 checkpoint alone | 408 | 4,096 |
| Native copy-ups and checkpoint during handoff | 16,910,430 | 16,920,576 |
| Optional verification restore staging alone | 16,910,022 | 16,916,480 |
| Native copy-ups, checkpoint and restore staging together | 33,820,452 | 33,837,056 |

The table uses file block counts on ext4. The unchanged base archive and base metadata sidecar occupied 3,153,920 B and 4,096 B respectively. Git data, directory blocks and the negative-control copies are outside the measurement. Live mode and mtime changes incur the native copy-up cost shown here. The smaller allocation applies after a quiescent handoff retires the native files.

Offline verification restored all four edited artifacts and matched 1,024 sampled reads to the native files. The runner then removed both the original uppers and restored staging. Fresh mount and reopen each verified all six files on direct FUSE and both merged worktrees, with zero upper files and zero decode errors. The direct lower retained all ten directory attribute rows. The overlays matched all six directories below their mount roots.

The legacy writer rejected a byte-identical edit. The metadata writer also rejected a one-byte mutation whose manifest declared unchanged content. Both controls exited before creating a checkpoint. This run covers regular-file permission bits and mtime for a single mapped owner/group, with ordinary OverlayFS copy-ups on ext4 and a V4 metadata checkpoint.

## Reproduce

Use the metadata-enabled checkpoint packer and mount binary with a compatible base archive packer. The runner selects real Cargo files from a private inventory and makes a temporary archive. It needs Linux FUSE, OverlayFS, unshare, Git and disposable ext4 scratch space.

```sh
python3 -B verify.py --inventory "$INVENTORY" --packer "$ARCHIVE_PACKER" \
  --tool "$CHECKPOINT_PACKER" --binary "$CHECKPOINT_MOUNT" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```

[Raw measurements](result.json) · [Runner](verify.py) · [Full-corpus combined metadata qualification](../README.md)
