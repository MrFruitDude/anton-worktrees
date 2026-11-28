# Btrfs worker CPU per maintenance pass

Anton now gets the mount ID, device, inode and owner of each pinned worktree root in one Linux statx call. If the kernel omits a field or refuses the call, the worker uses its previous descriptor and procfs checks. The database and Git files keep the same formats.

| Layout of 1,024 files | RC2 CPU | New CPU | Pairs with less CPU |
| --- | ---: | ---: | ---: |
| Independent copies | 129.3 ms | 104.3 ms | 6 of 6 |
| Already shared | 131.7 ms | 96.4 ms | 4 of 6 |

Each cell is the median child user plus system CPU for an entire maintenance pass across six alternating pairs. Both builds verified all 8 MiB on independent copies and skipped all 8 MiB on previously shared copies. The harness checked each file’s digest and native Git status after every trial. Timing on this shared Linux host varied. The test measures maintenance, with no T3 browser or SSD measurements. [Samples and executable hashes](root-identity.json) · [Runner](../root_identity.py)

The native suite passed. With mount-ID statx requests denied via a process-local seccomp filter, the identity test and all four Btrfs worker integration tests also passed. The checked descriptors included a directory renamed while open, its replacement, and a separate procfs mount.
