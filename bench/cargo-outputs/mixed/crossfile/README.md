# Cross-filename range sharing after alpha.5

The two experimental passes saved 2,015,232 more bytes, or 0.57% of the space retained by alpha.5, on the complete 12-worktree mixed Anton corpus. The passes read 1,763,074,048 bytes and wrote 12,271,616 bytes on the virtual data disk. This workload rules out the tested aligned-range pass as a practical way to recover substantial extra space. Although the kernel accepted many identical logical bytes, 128 KiB-aligned sharing released only about 2.2 MB of data extents and added metadata. The finer pass released no further data and added more metadata. Those results apply to these bounded passes on compressed Btrfs and this corpus.

| Phase | Whole Btrfs growth above empty | Change from previous phase | Logical bytes accepted |
| --- | ---: | ---: | ---: |
| alpha.5 baseline, same guest | 353,136,640 B |  | 1,548,483,119 |
| 128 KiB cross-filename anchors | 350,990,336 B | −2,146,304 B | 39,321,600 |
| 16 KiB cross-filename anchors, after 128 KiB | 351,121,408 B | +131,072 B | 37,322,752 |

The first cross-file pass reduced data extents by 2,211,840 B and added 65,536 B of metadata. The second left data extents unchanged and added 131,072 B of metadata. The two original reversed pairs retained 353,443,840 B and 353,398,784 B under alpha.5, against 891,895,808 B and 890,138,624 B under stock. The comparison for incremental release uses each remounted snapshot in the same guest.

| Cross-file pass | Device reads / ops | Device writes / ops | Wall / process CPU | Accepted ioctls |
| --- | ---: | ---: | ---: | ---: |
| 128 KiB | 879,747,072 B / 3,707 | 6,070,272 B / 373 | 21.652 s / 11.923 s | 251 |
| 16 KiB | 883,326,976 B / 5,536 | 6,201,344 B / 381 | 15.481 s / 12.326 s | 116 |

The runner recreated all 1,480 eligible files, totaling 2,661,710,220 logical bytes, on fresh zstd:3 Btrfs. The guest ran eager alpha.5, flushed and remounted, cleared its cache, then ran the experimental passes with the same flush, remount and cache-reset boundaries. The 16 KiB result is incremental to the 128 KiB pass. Device counters come from the guest data disk. Process CPU covers the runner and waited descendants. Remount I/O is recorded separately in the raw result.

The Rust tool screens aligned chunks by a SHA-256 prefix and considers only earlier files with a different basename. It coalesces adjacent matching anchors from one donor into runs from 128 KiB through 4 MiB. FIEMAP skips ranges already known to share complete mappings. Each submitted range goes through Btrfs `FIDEDUPERANGE`. The kernel's `bytes_deduped` records logical acceptance. Actual storage release is measured independently by subtracting post-remount Btrfs data, metadata and system allocation from the previous snapshot. The latter reflects compressed extents that may still have references and bookkeeping that a logical range counter cannot see.

The experiment caps the index at 262,144 keys, with at most four donor locations per key. It retains at most 64 MiB of FIEMAP records and allows at most 65,536 dedup ioctls per pass. The full trial peaked at 38,953 indexed keys, 39,269 donor locations and 1,148,112 B of stored FIEMAP records, with no work dropped at the ioctl cap. The first pass skipped 7,733,248 logical bytes already sharing a mapping. The second omitted 139,395,072 candidate bytes from runs shorter than 128 KiB.

After both passes, all 1,480 hashes and inode identities matched the inventory. Independent edits passed in all 154 duplicate groups, and Git remained clean. A separate native two-file control accepted one coalesced 256 KiB range across different filenames and preserved both hashes and independent writes.

## Reproduction

Build the Rust worker here with `cargo build --release --locked`. Use the inputs and the command in the [paired native study](../README.md), supplying `--cross-worker target/release/anton-mixed-crossfile` to this directory's runner. The published host script accepts a regenerated inventory, resolves the shared helpers here, and takes an explicit scratch directory. The raw record identifies the original measured guest and worker.

[Raw observations](result.json) · [Rust worker](src/main.rs) · [Guest runner](run.py) · [Two-file control](native-control.json) · [Linux kernel API](https://man7.org/linux/man-pages/man2/ioctl_fideduperange.2.html)
