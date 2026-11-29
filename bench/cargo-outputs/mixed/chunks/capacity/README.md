# Storage after editing mounted Rust artifacts

Across both trial orders the 12 fresh, writable worktrees occupied **86.57 to 86.64 MB**, against **850.74 MB** for the native control. A one-byte edit in one artifact per tree raised the mounted layout to **88.20 to 88.24 MB**. At 165 edited artifacts it occupied **165.52 MB**, a 5.14× reduction. OverlayFS had copied 235.13 MB of logical data into private writable layers for the 165 bytes that changed.

This comparison charges the archive, all writable layers, and Git registration to the same disk. We created 12 ordinary detached Git worktrees on the same commit. Each contained the Rust artifacts observed in its corresponding source worktree. The archive arm mounted only the ignored `target/` directory over the matching read-only archive subtree and gave each worktree its own writable OverlayFS upper. Git continued to own the tracked files and index.

![Btrfs storage before edits and after two levels of independent artifact edits](writable-storage.png)

Each edit flipped one byte in place. The final phase selected one representative from each of 154 repeated groups with the same relative path and SHA-256, on top of the 12 files edited in the first phase. The selections overlapped once, leaving 165 distinct edited files. The experiment verified all 1,480 content hashes at every phase in each arm. Tracked edits appeared in Git and restored cleanly. Reattaching the writable layers preserved the final contents. Registered worktrees were disposable. The tests used the archive's synthetic lower metadata.

We counted occupied data and metadata extents by copying the entire retained directory into a fresh offline 5 GiB Btrfs image at each checkpoint. Both arms used zstd level 3, single data and duplicated metadata and system blocks. Measurements include the empty filesystem's 327,680 bytes. These images capture the storage required to represent the result on Btrfs. The edits ran on host ext4 with overlay mounts, and image creation recompressed the files. The off-disk source corpus, installed software and single FUSE process are separate. This comparison measures capacity. It does not measure live Btrfs write amplification.

## Reproduce

Build the [portable packer](../portable/README.md) and the [Linux mount](../mount/README.md). Generate a manifest with the [Cargo inventory](../../inventory.py). Each worktree in the input must contain at least one file repeated at the same relative path in another worktree. The host needs user and mount namespaces, FUSE, OverlayFS, Git, and btrfs-progs with `mkfs.btrfs --rootdir --compress` and a block-group tree. Use several GiB of disposable space. The script enters a new namespace, creates both worktree families and temporary images there, unmounts the overlays and removes the temporary files at exit.

```sh
python3 compare.py --inventory "$MANIFEST" --archive "$ARCHIVE" \
  --mount-binary "$MOUNT_BINARY" --scratch "$SCRATCH" --output "$SCRATCH/result.json"
```

Use `--first mount` and a new output path to reverse the order. The public runner records the kernel, Git, Btrfs, archive and manifest identity, and hashes each final edited path and content together. The first trial's earlier runner compared the final digest multisets. Both trials checked each live path against the expected file contents.

[Stock first](result.json) · [Archive first](reverse.json)
