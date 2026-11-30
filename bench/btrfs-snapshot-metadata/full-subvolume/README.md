# Whole-subvolume snapshot worktrees on the public T3 source

Twelve linked worktrees of the 6,001-file public T3 source used **88.04 and 88.21 MB** in total, versus **756.90 and 750.12 MB** with stock Git, a **8.60× and 8.50×** whole-volume reduction in two reversed pairs. The total includes the clone, its Git database and filesystem metadata. The twelve linked worktrees together added about **1.5 MB** above the original checkout. Reading every file and directory of all 13 trees afterwards left the total unchanged. Creating the twelve worktrees and running each one's first status took **1.18 and 1.23 s** versus **28.70 and 22.30 s**. Device writes during those steps fell from about **808 MB to 17 MB**.

This approaches the **8.67×** ceiling of the [published storage budget](../../btrfs-ranges/worker-cost/installed-git/README.md#how-much-can-worktree-sharing-save-here). The original checkout and Git database alone occupied about 86.5 MB. A 10× total on this twelve-worktree fixture would need to shrink that base. Released RC7 used 290.6 MB on the same fixture.

## Method

The main checkout is cloned into a Btrfs subvolume. Each linked worktree is registered with native `git worktree add --no-checkout`. Its empty directory is then replaced by a read-write snapshot of the main subvolume. The snapshot's copied `.git` directory is replaced with Git's own gitfile, and the main index is reflinked into the worktree's admin directory. Snapshots preserve inode numbers, sizes and timestamps, so Git's stat cache matches without rehashing.

Before the first snapshot, the runner set the Btrfs no-atime inode flag (`chattr +A`) on every directory and regular file of the main checkout. It then ran `git update-index --refresh` once, because setting the flag changes each inode's ctime. This required no root privileges on the host Btrfs.

Without the flag, the default `relatime` mount updates a directory's atime the first time it is listed after creation. It does the same for a file the first time it is read. Each update copy-on-writes a shared metadata leaf. With plain snapshots, each first `git status` wrote about 9 MB as it listed every directory. Reading every file of all trees grew the totals from 174.65 to 218.73 MB and from 177.83 to 223.24 MB. With the flag, the same reads added nothing.

## Results

| Matrix and arm | Total above empty | After reading all 13 trees | Median create | Median first status | 12 creates + statuses | Device writes in those steps |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Refresh 1 stock | 756.90 MB | 756.81 MB | 1,896 ms | 423 ms | 28.70 s | 807.9 MB |
| Refresh 1 snapshot + no-atime | 88.04 MB | 88.04 MB | 37 ms | 42 ms | 1.18 s | 17.1 MB |
| Refresh 2 snapshot + no-atime | 88.21 MB | 88.21 MB | 39 ms | 51 ms | 1.23 s | 17.0 MB |
| Refresh 2 stock | 750.12 MB | 750.08 MB | 1,254 ms | 553 ms | 22.30 s | 809.2 MB |
| No-atime 1 plain snapshot | 174.65 MB | 218.73 MB | 29 ms | 802 ms | 10.31 s | 140.4 MB |
| No-atime 1 snapshot + no-atime, no refresh | 87.81 MB | 87.81 MB | 21 ms | 2,160 ms | 26.22 s | 17.0 MB |
| Layouts 1 seed snapshot | 171.55 MB | Not measured | 20 ms | 64 ms | 1.15 s | 114.1 MB |
| Layouts 2 seed snapshot | 169.94 MB | Not measured | 20 ms | 63 ms | 1.07 s | 113.3 MB |

MB is decimal. Totals are Btrfs data, metadata and system `disk_used` after `syncfs`, less the empty volume. Stock measured 749.81 to 756.90 MB across six guests, consistent with the published 749.78 MB. The flag and refresh took 1.29 and 1.41 s once per clone. That one-time cost is not included in the per-worktree columns. Without the refresh, the changed ctimes made every status rehash the tree. Each guest's create and status times exclude the clone. Device counters come from the guest's private virtual disk.

The seed variant snapshots a separate subvolume that is reflinked from the source, so untracked files in the main checkout never reach new worktrees. Its seed added about 12.4 MB, and it ran without the no-atime flag. A seed with the flag has not been measured. [Raw matrices](layouts.json) · [No-atime matrix](noatime.json) · [Refresh matrix](refresh.json)

## Checks and compatibility differences

Every arm in every guest passed the same checks:
- All 13 trees matched each Git object ID and mode for all 6,001 paths, and no tree contained extra files.
- Native status was clean and strict `fsck` passed.
- A same-size edit with its mtime restored was detected on default settings, and peer worktrees kept their original bytes.
- A commit in one linked worktree left the others clean and unchanged.
- Native `git worktree remove` deleted a snapshot worktree.

Snapshot worktrees differ from ordinary directories in several observable ways:
- Each linked worktree is a subvolume root with inode 256 and its own `st_dev`.
- Hard links and renames across worktrees fail with `EXDEV`, as a separate check on the host Btrfs confirmed. `find -xdev` and `du -x` stop at each worktree root.
- The main checkout's original files and directories no longer update their atime. Files created later are unaffected.
- The main-checkout layout snapshots the checkout's current state. Untracked and ignored files, and uncommitted edits, would appear in new worktrees unless the checkout is clean. A clean seed avoids this.
- The main checkout must live in a subvolume from clone time or be converted.

The guests ran Debian Git 2.47.3 and QEMU 10.0.13 from the container below, with the pinned host kernel `0dbd2280…`. The no-atime summary originally hashed the later guest file. Its corrected digest is recorded in the file. The runner was later changed only to hash its inputs at startup.

## Reproduce

Linux with KVM and Docker. The image supplies QEMU, Btrfs tools, Git and Python. The runner checks the bundle and kernel digests.

```sh
docker build -t anton-qemu:trixie bench/btrfs-snapshot-metadata/full-subvolume
python3 -B bench/btrfs-snapshot-metadata/full-subvolume/run.py --matrix refresh \
  --bundle "$T3_SOURCE_BUNDLE" --kernel "$GUEST_KERNEL" \
  --scratch "$SCRATCH" --output "$NEW_OUTPUT_DIR"
```

`--matrix layouts` and `--matrix noatime` run the other two comparisons. [Guest](guest.py) · [Runner](run.py) · [Image](Dockerfile)
