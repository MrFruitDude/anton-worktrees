# RC6 package checks

The public RC6 release contains six Rust archives and six SHA-256 sidecars. Each archive matched the digest in its GitHub release record and its sidecar. All six native CI jobs passed. The archive checks verified the command alias, executable architecture and license. The two Linux musl distributions have no ELF interpreter or dynamic dependencies. [Release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.6) · [Tagged CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46325570874) · [Asset evidence](packages.json)

Across four matched pairs on the same 6,001-file public T3 fixture, downloaded RC6 reduced median background CPU from **685 to 548 ms** and elapsed time from **1,169 to 907 ms**. CPU fell in all four pairs and elapsed time fell in three. Median writes were 23.54 MB with RC5 and 23.34 MB with RC6, with two pairs favoring each version. Every guest retained the same staged index, edits, checksums and file modes. [Device trials](device/source-method.md)

![Downloaded RC6 compared to RC5 for maintenance and to stock Git for tracked worktree storage](released.png)

| Downloaded package | Native verification |
| --- | --- |
| Linux x86-64 glibc on Btrfs | A private RC5 installation upgraded in place. The registration and shell profile survived. An actual temporary systemd user service invoked the installed command, shared 256 KiB and kept independent writes. Native Git restored, moved and removed the worktree. [Upgrade](package-linux.json) |
| Linux x86-64 glibc on Btrfs | RC5 shared the first 128 MiB of a file and exited at its budget limit. RC6 resumed at that exact byte offset, submitted just the remaining 33 KiB, and retained the inode and the expected SHA-256. A later write across the boundary remained private. A separate test covered an open shared mapping and hardlinks across maintenance. [Resume](package-resume.json) · [Runner](resume.py) · [Mapping](package-mapping.json) |
| Apple Silicon on APFS | The downloaded RC6 package upgraded a disposable RC5 installation, retained enrollment and used RC5’s seed immediately. Clean status, independent edits, symlink handling, native move and removal, and uninstall passed. Both installs used a private launch manager stub. [Checks](package-mac.json) · [Runner](package_mac.py) |

On Linux, packaged T3 created 12 stock Git worktrees before downloaded RC6 started watching. Including their main checkout, regular tracked data fell from **52.00 to 4.25 MiB (12.24×)**. The fixture began from one commit and included staged, unstaged and untracked changes. Existing descriptors stayed usable and later writes remained private. This counts unique tracked extents, excluding Git objects, indexes and filesystem metadata. [Downloaded RC6 result](package-t3.json) · [Reproducer](../../discovery-mount/leaf-markers/t3.py)

The source-built candidate benchmarks use different executable hashes from the distributed packages. Each result records which binary ran. [Worker measurements](README.md)
