# Linux checkpoint handoff probe

One FUSE-backed OverlayFS mount switched to a verified checkpoint at the same path. Four threads repeatedly opened the artifact and checked its full bytes and kernel mount ID during cutover. Every sampled open saw either the old overlay or its replacement. The raw mountpoint contained deliberately different bytes. A later write copied up into the new native upper and left the checkpoint and old upper unchanged.

| Client reference | Normal unmount | Read-only remount |
|---|---|---|
| Read FD | EBUSY | Succeeds |
| Write FD | EBUSY | EBUSY |
| Read mmap, descriptor closed | EBUSY | Not exercised |
| Shared writable mmap, descriptor closed | EBUSY | EBUSY |
| Working directory only | EBUSY | Not exercised |

The writable FD and shared mmap still took writes after the refused transition. The read FD still read the old generation after the read-only remount. New opens for writing received EROFS while it was read-only. A deliberately mismatched expected hash prevented sidecar publication, and the old generation resumed writes before any replacement was staged.

## What worked

1. Keep the old mount visible. Remount the OverlayFS superblock read-only before reading its native upper. Defer if the kernel reports EBUSY.
2. Pack the checkpoint and verify the replacement mounted at a private path. Use a fresh writable upper for the replacement.
3. Move the replacement beneath the old mount. With a pinned reader, a normal unmount returned EBUSY and new opens still reached the old generation.
4. Release old handles and retry normal unmount. On success, the staged overlay is immediately visible at the same path. [Linux move_mount(2)](https://kernel.googlesource.com/pub/scm/docs/man-pages/man-pages/%2B/99891e9f3c184347ce1616361e8b32fb04cffd1f/man/man2/move_mount.2)

## Limits

This is a maintenance window for one managed mount namespace. Writers can receive EROFS while the checkpoint is built or the old mount still has readers. Continual opens can postpone success. The supervisor needs control over admission, aliases, inherited mount views, and mount mutations. It must retain the old data until all such views have drained.

The lazy-unmount control demonstrated that an old writable handle can keep writing while new opens reach the unmanaged directory. The private namespace control demonstrated that even a successful normal unmount in the supervisor namespace can leave a cloned mount reachable from another namespace. The same-namespace EBUSY gate therefore cannot by itself authorize old upper retirement.

The probe retains old layers. Service integration, interruption recovery after staging, multi-worktree coordination, and a portable fallback remain unqualified. While a staged successor is pending, reopening the old mount for writes would make the successor stale.

## Reproduce

Use Linux with user and mount namespaces, FUSE, OverlayFS, a kernel with MOVE_MOUNT_BENEATH, util-linux with `mount --beneath`, Python 3.13+, and a writable scratch directory. Set `TMPDIR` to choose a filesystem with enough free space and a short path for the Unix sockets. Supply the compatible `mount-base`, `checkpoint`, and `mount-checkpoint` executables built in the [checkpoint demo](../demo/run.sh), plus a V5 archive with a suitable file in tree 00.

```sh
python3 probe.py V5_ARCHIVE BIN_DIRECTORY
```

The recorded run uses the prior final two-hop archive with SHA-256 `07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853`. The runner creates its own scratch and isolates both namespaces before mounting. [Raw observations](result.json)

A second run on the same kernel observed 12 opens on the old overlay and four on its replacement. Both runs preserved correct bytes and the copied-namespace control retained its old view. [Second run](repeat.json)
