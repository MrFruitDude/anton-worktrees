# Native writable fallback

Keep the original OverlayFS upper and work directories together with their exact lower generation. The released Linux checkpoint tools reopened those same directories after refusing to compact a fixture with native-only changes.

The first worktree retained an added file, a removed file, a renamed lower file, a symlink, hardlinks to the same inode and a user xattr. It also retained an empty directory and mode and nanosecond mtime changes to an existing directory and file. The file with only metadata changes kept its original digest. The second worktree’s full view stayed unchanged. An open reader still returned the renamed file’s bytes, and ordinary unmount returned `EBUSY` until the descriptor closed. The packer refused the detached layers without creating a new sidecar.

## Lower generation matters

An untouched file in the first worktree came from an existing V5 peer checkpoint. The original upper held no copy of it. A disposable, independently edited copy of the native layers reopened over the same archive and base metadata with an empty checkpoint in place of that predecessor. Additions, links and rename were visible, but the untouched file reverted from 94,208 bytes and mode `0640` to the archived original at 90,112 bytes and mode `0600`. OverlayFS accepted that mount.

A separate control retained the checkpoint and omitted the base metadata sidecar. The sibling file kept its digest and reverted to synthetic mode `0644` and epoch mtime. A fallback therefore needs the archive, predecessor checkpoint and base metadata that were in use at detach. Preserve their identities and tree mapping with the layer directories and mount options. Restarting the FUSE daemon from those inputs reproduced the view.

## Reopen

Quiesce users of the worktrees, detach the overlays with ordinary `umount`, then stop or detach the FUSE lower. Preserve the original directories. The Linux whiteout in this fixture was a character device with major and minor `0:0`.

Start the lower with the original inputs. In the same mount namespace, attach each worktree’s existing layers using its corresponding tree ordinal. These are the tested options.

```sh
"$BIN/anton-checkpoint-mount" "$BASE" "$PRIOR_CHECKPOINT" "$LOWER" "$SOCKET" \
  --base-metadata "$BASE_METADATA" --no-open
```

```sh
mount -t overlay overlay \
  -o "lowerdir=$LOWER/tree-00/target,upperdir=$LAYERS/upper-00,workdir=$LAYERS/work-00,userxattr,index=off" \
  "$TREE_00/target"
```

The fixture used two Git worktrees, ext4 scratch, file rename and Linux OverlayFS with the options above. Directory rename, crashes and other mount options are outside this result.

## Reproduce

Run from this directory with the unpacked [checkpoint tools bundle](../../../../../../docs/checkpoint-tools.md), Python 3.11+, Git, util-linux, Linux user namespaces, FUSE and OverlayFS. Use disposable ext4 scratch. The runner builds a synthetic fixture and keeps all mounts in a private namespace.

```sh
python3 -B verify.py --bin-dir "$BIN" --scratch "$SCRATCH" --output "$RESULT"
```

[Raw Linux result](linux-result.json)
