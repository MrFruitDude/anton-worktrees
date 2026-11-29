# Keeping writable rollback snapshots

The downloaded alpha.3 Linux kit represented four Git worktrees at three points in time in **4.67 MiB**. Keeping the original native rollback layers used **34.77 MiB**. Three native ext4 copies of the same four-worktree state used **181.19 MiB**. All three histories reopened after retiring the disposable originals. [Raw results](result.json)

![Disk space with two rollback views and the current worktrees](capacity.png)

The runner used a real 15,778,882-byte Rust library in four worktrees. Two sessions modified its archive-member timestamp, mode and nanosecond mtime in different worktrees. For each historical view the runner supplied the verified combined checkpoint and new private writable layers. The newest rollback and current view shared one immutable checkpoint inode. The test verified the four files and twelve visible directory records on each reopen. Eight compiler runs produced the same executable and output.

The compact store took **13.0× less space than native latest alone** and **38.8× less than three independent native copies** on this fixture. The replacement and original histories temporarily coexisted at **34.90 MiB**. Editing a rollback copied up one library and raised the compact store to **19.73 MiB**. Reopening that rollback recovered its new bytes, while the current worktrees and the other rollback retained their earlier state.

Counts sum allocated file and directory blocks on ext4, once per inode. They include Git metadata, the archive, sidecars, receipts, native layers and saved compiler page profiles. Source staging and RAM are outside the comparison. The benchmark coordinated retirement only in its own disposable store after reopening and verifying every replacement. The released service preserves existing generations. A private layer also requires its original checkpoint and base file to stay accessible. [Runner](verify.py) · [Extent of the measured storage](result.json)

## Forking a clean generation

The fork command creates an independent writable recovery receipt from a clean generation. The follow-up reopens latest and two writable rollbacks, with both hardlinked and copied checkpoint cases. [Fork procedure and qualification](fork/README.md)

On a second filesystem, native Btrfs reflinks also shared blocks across all three writable views. The measured gap was smaller and temporarily reversed after an edit. [Same-filesystem Btrfs comparison](btrfs/README.md)
