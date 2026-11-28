# Buffered Btrfs range comparison

On the public T3 corpus, the Rust worker reduced maintenance from 190 passes to 75 while retaining exactly the same 144,338,944 bytes of tracked data. It reads blocks from two files, groups equal neighboring blocks, then asks the kernel to verify and share each group. Changed or unequal blocks remain independent. [Implementation](https://github.com/MrFruitDude/anton-worktrees/tree/73c0cb8e69aa732d415f64b031f5c37fa998b6af)

## Public T3 source

| Metric | Previous range worker, two trials | Buffered worker, two trials |
| --- | ---: | ---: |
| Maintenance passes | 190 | 75 |
| Partial-range kernel calls | 18,607 | 442 |
| Bytes sent to the kernel for partial sharing | 349,609,984 | 39,469,056 |
| Additional userspace comparison reads requested | 0 | 205,299,712 |
| Partial bytes accepted | 39,469,056 | 39,469,056 |
| Total maintenance CPU | 10.35 and 10.49 s | 9.24 and 9.10 s |

All four runs used 13 native Git checkouts and verified 78,259 tracked files, Git status and independent edits. On both buffered runs, stock tracked file data fell from 1,576,071,168 to 144,338,944 bytes (10.92×). Including Git objects and worker state, allocated file data fell from 1,791,176,704 to 411,537,408 bytes (4.35×). FIEMAP excludes inline data and filesystem tree metadata. Using only the ordinary 15-minute timer would spread 75 maintenance passes over about 18.5 hours. The isolated clock times omit those waits. Host load varied across runs. [Controls and runner](../README.md) · [First](read-ahead-full.json.gz) · [Repeat](read-ahead-repeat.json.gz)

## Dedicated device I/O

![Previous and buffered Btrfs worker device I/O and CPU](device.png)

Four reversed-order pairs ran native Git and the workers on fresh Btrfs virtual disks. Two worktrees held 48 independently edited 256 KiB files. After enrollment the guest synchronized the filesystem and dropped cached data before measuring maintenance through its final flush. Every trial verified all bytes and clean Git status, then confirmed that editing one checkout left its peer intact. The fixture's physical device was isolated from the guest OS. Linux reported virtual device activity, which excludes host SSD firmware and wear.

| Median per trial | Previous | Buffered |
| --- | ---: | ---: |
| Maintenance passes | 23 | 4 |
| Read operations | 6,165 | 874 |
| Write operations | 931 | 340 |
| Read bytes | 24.30 MiB | 24.30 MiB |
| Write bytes | 11.27 MiB | 4.12 MiB |
| Guest CPU | 0.275 s | 0.090 s |
| Maintenance through flush | 0.540 s | 0.111 s |

Both workers shared the same 10.5 MiB per trial. Timing covers maintenance only. The earlier [comparison against ordinary Git](../../results/device-io-background.md) measured additional writes from running a worker. These four pairs compare two workers. [Device counters and checks](device.json) · [KVM runner](device.py) · [Chart script](chart.py) · [Installed CLI regression](installed.json)

## Packaged T3 browser

On the Linux nightly, median warm thread opening took 70.7 ms with stock Git, 72.2 ms with active maintenance and 70.9 ms with an idle worker. The corresponding p95 values were 85.2, 92.5 and 81.4 ms. Each arm contributed 36 clicks from three rotated blocks. Only three busy clicks contained a complete verified kernel range-sharing call. This limits conclusions about latency during active sharing. Stock Git created the 12 UI worktrees in all arms. Those and the worker's 30 backlog checkouts passed content and status checks. [Raw packaged browser results](browser.json) · [Runner](../ui/overlap.py)

## Try the experimental worker

The user service, discovery and Git commands use the ordinary Anton entry points. Follow the [installation guide](../../../docs/native-install.md) using the binary from this pinned branch build. Enroll a repository on Btrfs to run background maintenance with stock Git on PATH.

```sh
cargo install --locked --git https://github.com/MrFruitDude/anton-worktrees --rev 73c0cb8e69aa732d415f64b031f5c37fa998b6af anton-worktrees
"$HOME/.cargo/bin/strata-worktrees" install
"$HOME/.local/bin/anton-worktrees" register /path/to/repository
```
