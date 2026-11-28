# Single-open Linux discovery

Commit `cc911296527544562e90621838c60db63bb09109` changes `src/discovery.rs` on top of `f8024d2`. Discovery opens `child/.` using one `openat2` with `O_RDONLY | O_DIRECTORY | O_CLOEXEC`, retaining the no-mount-crossing, no-symlink and beneath-anchor flags. The final dot preserves the kernel's search-permission check on the child. A plain terminal open succeeded on a mode-0400 directory in the native check. The previous `openat(pin, ".")` and the combined `child/.` open both rejected it. Owner and group/other-write checks still run on the opened descriptor. The unused anchor duplicate was removed.

## Timing

The existing discovery-mount runner scanned 16 directories with 16 prospective worktrees each. Both release binaries completed every sweep in five ordinary `maintain` invocations. Each batch used 10 fresh-state pairs and alternated arm order on native Btrfs, Linux 7.2.15. CPU includes starting the worker for every pass.

| Measurement | Baseline | Single open |
|---|---:|---:|
| Batch 1 median child CPU | 20.866 ms | 18.683 ms |
| Batch 2 median child CPU | 20.200 ms | 18.197 ms |
| Combined median child CPU | 20.431 ms | 18.397 ms |
| Batch 1 median wall time | 485.2 ms | 745.8 ms |
| Batch 2 median wall time | 98.5 ms | 85.5 ms |

The candidate used less CPU in all 20 pairs, with a paired median saving of 2.091 ms. Wall-time direction varied between batches.

## Kernel calls and guard parity

One separately traced full sweep per arm reduced worker syscalls from 11,139 to 8,415, a 24.5% reduction. The 800 guarded `openat2` calls stayed constant and returned directory descriptors directly. The candidate removed 800 `openat` calls, 562 descriptor duplications and 1,362 closes. Metadata, mount checks and directory reads matched exactly.

Both binaries discovered a clean native Btrfs linked worktree and shared 65,536 tracked bytes. Both rejected the group-writable tree, the mode-0400 search-denied tree, the symlink, a saved directory replaced by a regular file or FIFO, and a same-device Btrfs bind mount created in a disposable mount namespace. The new direct unit test checked the kernel errors for the permission and file-type cases. All 30 Rust tests, strict Clippy, Rust formatting and Git diff checks passed.

[First batch](discovery-mount-paired.json) · [Repeat batch](discovery-mount-repeat.json) · [Syscall counts](syscalls.json) · [Guard parity](guard-parity.json) · [Bind-mount parity](bind-parity.json)


To reproduce on Btrfs, build the baseline and candidate release executables as `baseline` and `candidate` next to the scripts. Use the [paired runner](../measure.py) for timing. Compile the Linux x86-64 child-process syscall counter using `cc -O2 syscalls.c -o syscalls` and run `python3 trace-counts.py` from a disposable copy for counts. [Counter](syscalls.c) · [Parity runner](guard-parity.py)
