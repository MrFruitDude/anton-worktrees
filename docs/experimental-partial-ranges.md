# Experimental Btrfs range sharing

This branch gives the Linux worker a second pass for different Git revisions of the same tracked path. The existing exact-blob queue runs first. Stock Git and the existing maintenance timer use the same entry points.

The worker looks up candidates in its existing SQLite index. It considers up to four older rows with the same relative path and Git mode and picks one safe donor. It uses the ordinary owner, mount, hardlink and symlink checks for both descriptors. The kernel compares each range with `FIDEDUPERANGE` before sharing it. Unequal files use their common block-aligned prefix. The final partial block stays outside the experiment.

Each pass considers up to 2,048 indexed rows. Partial work uses the remaining file and byte budgets after the exact worker, up to 128 ioctls and a combined 16 MiB of comparison reads and submitted ranges. With room for just one or two blocks, it asks the kernel to compare each block directly. With a larger budget it reads windows of up to 256 KiB from each pinned descriptor, compares filesystem blocks and submits each contiguous equal run for independent kernel verification. If a file changes after the read, the kernel can reject the range. It skips files with fewer than eight common blocks. After 32 differing blocks with zero bytes accepted, it retires that pair for the current inode signatures. Similar files with a long differing prefix can miss later matches.

SQLite keeps a cursor and at most one in-progress comparison. A later `maintain` invocation resumes the range if both inode identities still match. A cache of up to 8,192 identity pairs covers completed and negative comparisons across index rewrites. Ordinary idle passes leave the partial cursor alone. Newly changed Git indexes feed the cursor through the existing worker. A dirty edit to a completed pair keeps normal copy-on-write behavior until a later tracked index change offers it again. Older workers can still use the same database and exact-blob queue.

The `partial` object in maintenance output reports extra file checks, ioctls, comparison bytes requested from both files, and submitted or accepted bytes. Comparison reads can hit the page cache. The counter charges the entire requested window, including a failed read. Existing fields continue to describe the exact-blob worker. Kernel-accepted bytes can include already-shared extents.

## Qualification

Run the existing Rust suite on Linux with a Btrfs fixture directory and `STRATA_REQUIRE_NATIVE=1`. The installed-command probe tests the experimental path through independent `maintain` processes. It runs a private installer with a fixture systemctl stub and checks the unchanged timer text.

```sh
cargo build --release --locked
python3 tests/partial_maintain.py --binary target/release/strata-worktrees
```

## Compact worktree keys

On a new enrollment this build stores Git's worktree administrative ID in each indexed row. It obtains the absolute worktree path from Git at each maintenance pass, and still checks the owner, mount and directory identity before opening files. Git's main worktree uses the empty ID. Moving a linked checkout preserves its existing administrative ID. Ambiguous IDs suspend that scan.

A repository with an existing v2 database continues to use its existing layout and resume cursor. New compact queues have a distinct v3 filename. If an older binary is used later it can create a v2 queue. Subsequent runs prefer v2, and leave the earlier private v3 file intact. Mixed-version use can therefore retain two private caches. There is no automatic conversion of preexisting v2 caches in this experiment.

### Shared path dictionary

New v4 databases store each distinct Git pathname once. File rows and their indexes use integer keys. The dictionary stores the original pathname bytes, including non-UTF-8 names. Reindexing retires unused entries, and the database gives new entries fresh IDs. Kernel comparisons still use pinned filesystem descriptors.

This worker checks for v2, then v3, before creating v4. An existing queue resumes in its original format. Running an older binary after starting v4 can leave two caches on disk. The installed compatibility probe covers v2 and v3 upgrades, moving a worktree, renaming a non-UTF-8 file, and independent writes.
