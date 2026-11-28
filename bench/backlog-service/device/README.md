# Btrfs backlog device I/O

Backlog reduced activations from seven to five in both pairs. Both modes did seven work quanta and read about 50.8 MB. Backlog wrote 32,768 and 163,840 additional bytes. Drain time moved in opposite directions across the two pairs.

This test compares the same Linux worker with and without the experimental `--backlog` setting. Two reversed pairs use four fresh 768 MiB Btrfs devices behind virtio in networkless, one-vCPU KVM guests. The worker binary and Linux kernel are identified by SHA-256 in [the observations](results.json).

The fixture matches [the service benchmark](../run.py). Nine worktrees each hold 640 seeded 8,192-byte files. One private edit keeps its size and mtime. The fixture disables compression so FIEMAP can measure unique tracked allocations. Git setup, registration, baseline verification and a guest cache drop precede timing. The guest reads the dedicated vdb block counters before maintenance and after the queue drains and `syncfs` completes. Root-system traffic is on vda. Before each run, a flushed then evicted 1 MiB control file proves the vdb read counter advances. Per-activation counters omit delayed writes that complete outside that activation. The drain total includes them.

Each activation runs with nice 15 and idle I/O priority. When it returns a limited report, the test waits 250 ms before launching the next activation. Both arms drain to the worker's terminal state, followed by five separately counted idle checks. The guest checks the 2,048-file, two-reindex and 128 MiB limits for each reported quantum, plus the eight-quantum maximum for an activation. All worktree files and Git status are checked after timing. A second size- and mtime-restored edit verifies copy-on-write isolation from the source and all sibling worktrees.

| Pair | Mode | Activations | Quanta | Drain s | Worker CPU s | Longest activation s | Read bytes | Read ops | Write bytes | Write ops |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Single | 7 | 7 | 15.885 | 1.570 | 3.394 | 50,786,304 | 11,721 | 12,693,504 | 354 |
| 1 | Backlog | 5 | 7 | 16.724 | 1.503 | 5.876 | 50,720,768 | 11,717 | 12,726,272 | 350 |
| 2 | Backlog | 5 | 7 | 21.365 | 1.508 | 5.333 | 50,819,072 | 11,723 | 12,824,576 | 354 |
| 2 | Single | 7 | 7 | 24.042 | 1.455 | 9.298 | 50,786,304 | 11,721 | 12,660,736 | 352 |

Each trial dropped tracked allocation from 47,185,920 to 5,251,072 bytes and accepted 41,934,848 bytes out of 41,967,616 submitted. All four had identical content and Git status, detected the restored-mtime edit, and preserved the source and peer files. Each positive control read 1,048,576 device bytes in one operation. All 20 idle checks together caused zero device I/O.

Drain time includes the simulated 250 ms waits and ends before the final flush. The I/O columns include the flush. These paired observations establish lower activation count at nearly the same virtual-device traffic. Mixed CPU and wall results on these two pairs do not establish lower latency. The run measures one small, warmable Git workload and virtual guest counters.

## Reproduce

Run from the repository root on a Linux host with KVM, a bootable kernel with built-in virtio, ext4 and Btrfs, and normal Git, e2fsprogs and btrfs-progs tooling.

```sh
python3 bench/backlog-service/device/run.py \
  --binary "$BACKLOG_EXPERIMENT_BINARY" --qemu "$QEMU" --kernel "$KERNEL" \
  --bios-dir "$QEMU_BIOS_DIR" --output "$NEW_RESULTS_DIR"
```
