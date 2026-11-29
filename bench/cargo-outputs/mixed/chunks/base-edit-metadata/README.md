# Base and edited metadata on one checkpoint mount

Capture reads the original Cargo files and directories on the host, checks every source file against its archived size and SHA-256, and writes an archive-bound `ANTMETA1` sidecar. The checkpoint packer independently captures permissions, owner, group and nanosecond mtime for edited files in a private upper layout. The read-only FUSE lower exposes the saved base directories and unchanged files with their captured attributes. Edited files take their attributes and content from the checkpoint.

The native Linux regression uses two small projected trees with four Cargo artifacts, eight directories and one novel edit in a V4 checkpoint. The full run uses the actual two-hop archive and 155 recorded cross-tree replacements at different lengths. Every edited file was given a distinct nanosecond mtime and a mode different from its base row. The full checkpoint uses V5 peer references for all 155 edits.

Each trial starts FUSE twice from the same archive and sidecars. It verifies file size, SHA-256, permission bits, mapped owner/group, and exact mtime on the direct lower and the overlaid worktrees. The direct lower also verifies every projected directory and the expected file/directory sets. Overlay checks cover directories below each mounted `target/`; the synthetic worktree and overlay mount roots use their own attributes. The overlays started empty, Git status stayed clean, and all mounts closed. The edited lower rows report empty xattrs and `ENODATA` on an absent name. Lower mount flags include read-only, noexec, noatime, nosuid and nodev.

The reader rejected an invalid checksum, a mismatched archive digest, a mismatched owner, invalid directory and file counts, incorrect directory/file partitioning with a valid total count, and invalid mode bits. Content-only V2 and V3 checkpoints still mounted with the historical synthetic attributes. Combining it with a base metadata sidecar was rejected because its edits have no captured attributes.

The fixture covers eligible caller-owned, single-link regular artifacts and their projected directories. It does not reconstruct original atime or ctime, birthtime, inode identity, link count, ACLs, arbitrary xattrs, or directory edits. This qualification did not test migration of sidecars between accounts or namespaces, existing open handles, or recovery after a failed live mount.

## Measurements

Each combined mount verified the following paths. The second mount used a new daemon and the same immutable inputs. Daemon telemetry recorded zero decode errors.

| Verified per mount | Small V4 | Full V5 |
| --- | ---: | ---: |
| Direct files including edited content and attributes | 4 | 1,480 |
| Edited files taking checkpoint attributes | 1 | 155 |
| Direct projected directories | 8 | 56 |
| Merged files | 4 | 1,480 |
| Merged directories below the overlay roots | 4 | 32 |
| Merged Git worktrees | 2 | 12 |

| Full-corpus sidecar | Logical bytes | Ext4 allocated bytes |
| --- | ---: | ---: |
| Base attributes for 1,536 paths | 15,448 | 16,384 |
| V5 checkpoint with metadata for 155 edits | 11,546 | 12,288 |
| V3 content-only control for the same 155 edits | 8,756 | 12,288 |

Edited metadata added 2,790 logical bytes to the checkpoint, or 18 bytes per edit. Keeping the archive and V5 checkpoint fixed, the base sidecar increased occupied Btrfs storage from 75,907,072 B to 75,915,264 B. The 8,192 B increase was data allocation in matched offline sizing images using Zstd level 3, data SINGLE and metadata/system DUP. These figures cover the archive and sidecars. They exclude Git worktrees, native copy-ups and real-time filesystem overhead.

Full source capture including content verification took 6.54 s. On fresh mount and reopen, FUSE was ready in 362.5 ms. The direct verification passes took 10.91 s and 10.88 s, and merged verification took 5.91 s and 5.84 s. These are single-run observations with no forced cold cache or inference about metadata overhead.

## Reproduce

Build the sibling [checkpoint](../upper-checkpoint/Cargo.toml) package and bring a compatible archive packer for the small fixture. Use disposable ext4 scratch storage. The runner also uses `mkfs.btrfs` and `btrfs inspect-internal` for matched compressed sizing images. It needs Linux FUSE, user namespaces, OverlayFS and Git. The private inventory provides access to the real artifacts.

```sh
python3 -B verify.py --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --packer "$ARCHIVE_PACKER" --tool "$CHECKPOINT_PACKER" \
  --binary "$CHECKPOINT_MOUNT" --scratch "$SCRATCH" --output "$OUTPUT"
```

[Aggregate measurements and checks](result.json) · [Qualification runner](verify.py)
