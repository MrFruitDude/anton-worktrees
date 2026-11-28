# Btrfs background maintenance with stock Git

Background maintenance saved **45.09 to 45.74 MiB in every pair**, with zero measured device reads in either arm. It added **12.51 to 14.11 MiB of writes** and **736 to 859 write operations** per pair. This configuration helps when retained disk space matters. The measurements support neither a total I/O reduction nor a faster warm reopen.

| Median per four-worktree run | Stock Git | Git + background worker |
|---|---:|---:|
| Allocation before maintenance | 74.75 MiB | 74.72 MiB |
| Final allocation | 74.77 MiB | 29.33 MiB |
| Device read bytes / operations | 0 / 0 | 0 / 0 |
| Device writes | 87.52 MiB | 101.31 MiB |
| Device write operations | 4,766 | 5,562.5 |
| Guest busy CPU | 1.82 s | 2.34 s |
| End-to-end elapsed, including idle waits | 6.96 s | 7.37 s |
| Four stock Git worktree adds | 1,322 ms | 830 ms |
| Four idle waits | 4.002 s | 4.001 s |
| Four warm opens / reads / statuses | 9 / 1 / 171 ms | 18 / 1 / 238 ms |
| Four combined warm reopens | 182 ms | 258 ms |

Each cell is a median over four trials. The same Git binary and arguments handled every checkout before maintenance ran. The shared host had variable load, and the creation times do not establish a foreground speedup. Warm open/read/status took 46 to 151 ms longer per four worktrees in all four pairs. This measures command-line Git and file access. T3 application latency requires its own test.

## What the worker did

Both arms waited one second in each of four slots. Only the registered arm then ran the installed service's native command in a private systemd user manager, as UID 1000 with Nice=15, idle I/O scheduling and default worker budgets. Explicit starts compressed the installed timer's one-minute startup and 15-minute repeat delay. The oneshot recorded stdout/stderr on the separate system disk. The trial measured worker and wait windows independently.

| Service invocation | Worktrees newly indexed | Status | Allocation after slot | Worker-window writes |
|---|---:|---|---:|---:|
| 1 | 2 | Limited | 63.45 MiB | 4.60 MiB |
| 2 | 2 | Limited | 40.68 MiB | 5.13 MiB |
| 3 | 1 | Complete | 29.33 MiB | 3.63 MiB |
| 4 | 0 | Idle | 29.33 MiB | 0 MiB |

Across the four service invocations, the median was **1.04 s elapsed, 0.72 s guest busy CPU, 13.42 MiB written and 805.5 write operations**. The fourth invocation took 96 ms and 0.03 s guest busy CPU. Its device counters recorded zero reads and writes in every trial. Whole-run write totals include registration, Git, worker state and Btrfs metadata.

For this configuration, install Anton under the regular user, register the repository with `~/.local/bin/anton-worktrees register /path/to/repository`, and keep the existing Git on PATH. The measured workflow ran no foreground adapter or explicit warm command. All 16 Anton checkouts used stock Git. No seed tree was created.

## Fixture and accounting

- Four balanced-order pairs, each arm in a fresh networkless, two-vCPU KVM guest at host nice 15, with a dedicated 2 GiB Btrfs virtio device, data SINGLE, metadata DUP, noatime, uncompressed. The Git binary was 2.56.0.
- Source fixture comprised all 915 regular C and header files from Git 2.47.2, 11,301,972 bytes per checkout. Each arm prepared the same source commit, added four named branches from HEAD with ordinary Git, checked clean status, and made one distinct private edit per worktree. Each pair used identical edit and read paths.
- After the maintenance slots, each warm open resolved its worktree root and HEAD, read 12 selected files, and ran dirty status. Full SHA-256 verification outside timing checked all 915 files in the source and each worktree against the expected bytes including the private edits. Each pair matched and all status checks passed.
- The earlier adapter experiment used 128 equal-sized random files, detached worktrees, explicit seed warmup, a full checksum read at creation, two edits per checkout and one maintenance pass. The workloads and allocation methods differ. Their totals should be compared only within their respective experiments.
- Virtual device counters came from `/sys/block/vdb/stat`. The runner flushed the fixture with `syncfs` after each action. All eight positive controls registered 1,048,576 read bytes and 1,355,776 write bytes before the workload. Natural cache state served all measured workload reads. The experiment does not measure physical SSD traffic, cold opens or cache eviction over real timer intervals.
- Allocation at every checkpoint sums Btrfs `allocation/{data,metadata,system}/disk_used` less the same empty-volume baseline. It includes the Git repository, linked checkouts, worker state and replicated metadata. Both arms used the same baseline rule. Preinstalled executables and OS files were on the separate root disk.
- Guest busy CPU sums user, nice, system, IRQ and softIRQ ticks across the two guest CPUs, including the worker and kernel writeback. Phase CPU and I/O include the flush. Action timing excludes the flush, and the raw file includes both durations. End-to-end spans preparation through the final warm status and flush.

## Provenance

The 11 archived Rust source and Cargo files matched commit `c2bef6be6a97273b92fe79880f5ea88c4002421d` byte for byte. The binary hash matches the previous isolated device experiment. Digests are SHA-256.

| Input | Digest |
|---|---|
| Product source archive | `0aefd603128a0af7aa0c994ccca14f3fb2572284165f73a2276a13fd6cea1544` |
| Linux release executable | `a6b959270370b2e26ae3312f2439ff453b54236a7d5891d2e8b827861c09b73c` |
| Git 2.47.2 source tar.xz | `b19268be6b6f1556b47a9dd834272e167d3a75740cdcd283cf3812edffe3930f` |
| Variant runner | `a49d79b4ad9804e148ecad2ca09f97ec50a7af0b006d0a9cd816dd0e5600e619` |

The raw file also pins the kernel and both reused benchmark modules. [Raw trials](device-io-background-btrfs.json) · [Runner](../background_device_io.py) · [Public fixture archive](https://www.kernel.org/pub/software/scm/git/git-2.47.2.tar.xz)
