# Keeping live file mappings coherent

A file already placed in its native writable layer before the first open passed two checks that failed on the archive-backed OverlayFS path. An earlier read-only shared mapping saw a later write through a hardlink, and both hardlink names immediately reported the same file identity. All four worktrees still had independent files and locks. The other three worktrees kept the original bytes and directory attributes. These observations apply to the explicitly pinned paths. [Archive-backed control](../overlay-identity/README.md)

The downloaded alpha.4 kit verified and pinned four copies of a 15,778,882-byte Rust library before exposing the mounts. Both filesystems preserved the change and hardlink after reopening. Native file copies served as the positive control.

| Writable filesystem | How the four native files were created | Observed pin preparation |
|---|---|---:|
| Btrfs | One copy and three successful reflinks | 945 ms |
| ext4 | Four independent copies | 817 ms |

Each row is a single run. Preparation includes verifying bytes and metadata. Reflinks share data blocks while each worktree keeps its own writable inode. A separate Btrfs image study measured the retained storage cost of this library. [Btrfs raw run](btrfs.json) · [ext4 raw run](ext4.json) · [Storage measurement](../../hot-capacity/README.md)

## Reproduce

The fixture defaults to synthetic data. Add the recorded Cargo archive with `--archive` to select the measured library. The runner creates four private trees, attaches disposable mounts, checks live mappings and hardlinks, reopens, and removes the scratch data. Run it once per backing filesystem, using a short scratch path for the Linux socket.

```sh
python3 -B verify.py --writer "$BIN/anton-archive" --checkpoint "$BIN/anton-checkpoint" \
  --mount "$BIN/anton-checkpoint-mount" --pin "$BIN/anton-pin" \
  --scratch "$SCRATCH" --output "$RESULT"
```
