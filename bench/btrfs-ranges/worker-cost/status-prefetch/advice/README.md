# Applying a kernel read hint to the first status

Giving Linux a `POSIX_FADV_WILLNEED` hint removed the helper's 1.37 GB of userspace payload reads across twelve first statuses. Git still read and checked every file it needed. Each route sent four workers through the same tracked paths. Both modes used the same test binary, on four fresh two-vCPU Btrfs guests in reversed order. [Raw trials](results.json)

| Mode | Median create + first status, blocks 1 / 2 | CPU across 12 first statuses, blocks 1 / 2 | Checkout-phase device read ops, blocks 1 / 2 | Checkout-phase device writes, blocks 1 / 2 |
| --- | ---: | ---: | ---: | ---: |
| Buffered reads | 1.135 / 1.522 s | 13.38 / 16.60 s | 41,052 / 41,051 | 154.17 / 155.34 MB |
| Kernel advice | 1.185 / 1.199 s | 13.43 / 13.44 s | 40,332 / 40,333 | 153.31 / 152.40 MB |

The hint reduced read operations by about 1.75% in both blocks. Device read bytes were identical in the first block and within 98,304 bytes in the second. Latency and first-status CPU changed direction between blocks. A successful hint records the requested logical range. The counters on each isolated device measure the kernel's actual traffic.

A separate syscall trace on 64 edited files recorded 64 successful kernel hints in advice mode and none in buffered mode. Both commands returned the same dirty-status bytes as native Git and a dangling tracked symlink was left alone.

All 48 worktrees used the seed and matched Git's normal bytes, modes and edit behavior. The 6,001-file Git pack passed strict fsck in all four guests. Measurement covers native status in this fixture. The packaged T3 study used the buffered variant. [T3 results](../t3/README.md)

To reproduce, copy the adjacent `prefetch.rs` into a private directory, apply `mode.patch` there and build with `rustc --edition=2021 -O prefetch.rs -o prefetch`. Use the adjacent KVM runner with `--compare-advice` and pass this executable as `--binary`. The measured executable SHA-256 is in the raw trials. [Patch](mode.patch) · [Runner](../run.py)
