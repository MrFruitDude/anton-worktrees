# File identity across writable overlays

Four writable worktrees shared one read-only FUSE subtree and kept their writes isolated. Both shared and distinct FUSE lower layouts diverged from the native ext4 control during copy-up. A new hardlink could appear to be a different file until reopen, and an earlier shared memory mapping kept stale bytes. The compatibility gate stopped the compiler benchmark.

| Fixture | Cross-tree `samefile` before writes | Same-worktree hardlink `samefile` after link | Earlier shared mapping sees write |
|---|---|---|---|
| Four ext4 copies | False for all pairs | True | Yes |
| Four distinct FUSE lower inodes, default or `xino=on` | False for all pairs | False until reopen | No |
| One canonical FUSE lower inode, default or `xino=on` | False for all pairs | False until reopen | No |

The canonical arms used one lower file with the same device and inode in every attachment. The merged paths exposed distinct devices and independent cross-tree file locks on this kernel. Linking the still lower-backed file copied it into the first upper. Both visible names reported link count 2 and shared the modified byte, but their `(st_dev, st_ino)` pairs differed. A fresh mount restored alias identity. The earlier read-only `MAP_SHARED` mapping still showed byte 33 after the shared writable mapping through the alias wrote byte 32. A subsequent read from the earlier descriptor showed byte 32. The sibling’s earlier descriptor and mapping kept byte 33. The Linux documentation describes this mapping limitation. [Linux OverlayFS non-standard behavior](https://docs.kernel.org/filesystems/overlayfs.html#non-standard-behavior)

Changing the first directory’s mode and nanosecond mtime affected only that worktree. Modified bytes, hardlinks and directory attributes survived reopening the original upper/work pairs. The other three trees and all FUSE lower bytes kept their original digests. Requesting `index=on,xino=on` still mounted with effective `index=off`; the same two discrepancies remained. [Linux OverlayFS inode and layer options](https://docs.kernel.org/filesystems/overlayfs.html#inode-properties)

## Eligibility

Whole-tree reuse would require the same effective target paths, file bytes, directory and file attributes, and supported link topology after checkpoint edits. Four occurrences of the selected Rust library shared bytes, while all 12 recorded complete target inventories differed by path, size or SHA-256. The controlled fixture used the exact 15,778,882-byte archived Rust library as each of four complete minimal compiler targets, with matching modes, mapped ownership and nanosecond timestamps. Both FUSE layouts used that same archive and metadata. [Recorded Rust compiler fixture](../../t3-compiler/README.md)

## Reproduce

Use Linux x86-64 with FUSE, OverlayFS, unprivileged namespaces, Python 3.11+ and util-linux. The standalone runner builds four identical projections from a synthetic file by default. Set `BIN` to the unpacked checkpoint tools directory and use disposable ext4 scratch. [Checkpoint tools](../../../../../../docs/checkpoint-tools.md)

```sh
python3 -B verify.py --writer "$BIN/anton-archive" --checkpoint "$BIN/anton-checkpoint" \
  --mount "$BIN/anton-checkpoint-mount" --scratch "$SCRATCH" --output "$RESULT"
```

Add `--archive "$RECORDED_ARCHIVE" --inventory "$RECORDED_INVENTORY"` for the exact library test recorded below.

[Raw identity, link, mmap and reopen results](linux-result.json)
