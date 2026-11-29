# Large compiled Rust dependencies on Btrfs

Twelve ordinary Git worktrees containing the same four compiled library and metadata files used **235.3 to 235.4 MiB with stock Git and 21.1 to 21.4 MiB with Anton**, about **11.1× less physical storage**. These worktrees each contained one tracked ignore file and 58.2 MiB of ignored Rust build outputs. This measures a workload dominated by duplicates. A read-only inventory of the repository's actual worktrees found another 817 MB of equal logical content in this size class. Physical savings on those live worktrees were not measured. [Inventory](inventory.json)

![Whole-volume storage, cold maintenance reads and writes for stock Git and Anton](storage-and-io.png)

| Twelve-worktree workload | Stock Git | Anton |
|---|---:|---:|
| Retained allocation after remount | 235.3–235.4 MiB | 21.1–21.4 MiB |
| Maintenance reads with freshly written files | 0 | 0 |
| Maintenance reads after remount | 0 | 234.1 MiB |
| All writes, setup through final remount | 238.6–239.3 MiB | 257.5–258.8 MiB |
| First full read by a consumer, device bytes | 233.6–233.7 MiB | 235.8–235.9 MiB |
| Immediate repeat, device bytes | 0 | 0 |

Each cache condition used two reversed pairs on four fresh volumes. Stock used ordinary Git with no Anton process, registration or state directory. The same Git created all candidate worktrees. The enabled worker ran after the four artifacts had been copied into each worktree. The full window includes those original writes and any subsequent filesystem or queue updates. Candidate maintenance spent 1.12–1.36 s of process CPU warm and 1.38–4.04 s cold. Each candidate took 42 bounded invocations to finish. We drove these passes consecutively. The installed user timer normally waits 15 minutes between passes. [Warm maintenance trials](stock-consumer-warm.json) · [Cold maintenance trials](stock-consumer-cold.json) · [Earlier cold pair](stock-cold-12.json)

The first consumer pass read and SHA-256 verified 732,649,236 logical bytes from all 48 files. Reads used normal file descriptors after a remount. Their combined device bytes rose about 1% with sharing. Every immediate second pass recorded zero device reads. Timing varied widely under concurrent host load. These trials establish neither a load-time advantage nor a latency guarantee.

## What was measured

* A read-only scan of 33 registered worktrees found Cargo artifacts in 12. Among 1,788 independent inodes, exact profile, basename, size and SHA-256 matched for 776,452,159 extra logical bytes in the older size class and 817,243,291 bytes in the new one. Of the 14 matching large-file groups, we chose the largest qualifying debug and release library/metadata pair up to 32 MiB. They are four actual zerocopy artifacts compiled for this public repository. The original inventory saw eleven copies per debug file and four per release file. The twelve-copy guest fixture is a scaling test. [Sampler](inventory_large.py)
* Each trial used a fresh, networkless two-vCPU KVM guest, a dedicated 768 MiB Btrfs disk, single data and duplicated metadata, with zstd level 3 and noatime. Allocation is the difference in Btrfs data, metadata and system `disk_used` above the fresh volume baseline after remount. Disk requests and bytes are for the guest data device. The host SSD may perform different I/O.
* At first, each worktree had distinct inodes and disjoint extent mappings. The kernel compared the ranges in chunks of at most 4 MiB, with at most 16 MiB of comparison or verified-skip work across profiles per pass. Positive extent matches appeared for all four artifacts. The first version of the harness required all whole-file extent maps to converge. Btrfs retained different extent boundaries, so we tested matching logical and physical ranges directly and measured space through the allocator. Accepted bytes are logical comparison results.
* Every final checksum matched, `ar t` opened the libraries, all worktrees remained clean, and changing one copy left all others byte-identical. Separately, two independent offline Cargo builds produced larger files, then the consuming programs relinked and ran against shared dependencies in debug and release. Cargo reported the dependencies fresh at all four relinks. [Cargo relink evidence](native.json)
* The earlier four-worktree comparison used the previous bounded worker as the control. It used 78.5 MiB versus 20.1 MiB. At twelve trees the old worker used 235.4 MiB versus 21.2 MiB. This control retained Anton registration and tracked-file maintenance in both arms. [Four-worktree trials](device.json) · [Twelve-worktree trials](device-12.json)

## Cargo 1.100 compatibility

The first CI run exposed a real coverage gap. Cargo 1.100.1 moved these intermediate files from `target/<profile>/deps` to `target/<profile>/build/<package>/<unit>/out`. On four independently compiled file pairs, the flat-directory worker accepted zero bytes. The follow-up scans both formats with the same work budget, keeps separate cursors, and checks each new library's filename against its unit ID. Six native Linux and macOS builds passed, including a real downstream Cargo relink with the static Linux package. [Rust implementation](https://github.com/MrFruitDude/anton-worktrees/tree/68ee15519285595944d65fbd210db58dd6536db4) · [Six-target CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46291046969) · [Cargo's build layout](https://doc.rust-lang.org/cargo/reference/build-cache.html)

On Cargo 1.100.1 the same two-worktree consumer test accepted 346,034,706 bytes of large library ranges. Each of four downstream applications relinked with its dependency marked fresh, then ran correctly. A downloaded, checksum-verified x86-64 static Linux package also passed the four relinks using Cargo 1.99.1. The same archive shared a real 1.100.1 debug library when launched by a transient systemd user service. Afterward both worktrees were clean, and changing one file preserved the other's original checksum. [Current Cargo](exact-modern.json) · [Downloaded package with classic Cargo](package-classic.json) · [Service run](package-service.json) · [Scheduler harness](service.py)

A second volume experiment rebuilt the four zerocopy artifacts with Cargo 1.100.1 and placed them in their actual build-unit paths. All 48 worktrees passed. Both pairs retained 246,120,448 bytes with stock Git and 22,331,392 bytes with Anton, **11.02× less storage**. Both arms recorded zero maintenance device reads on warm files. Anton wrote 270.3–270.6 MB from setup through remount, versus 249.6–249.8 MB stock. [Modern corpus](modern-corpus.json) · [Paired trials](modern-device.json)

## Packaged T3

On Linux, all 16 measured thread opens showed the intended transcript. Seven of eight candidate clicks overlapped a successful kernel call while the large Cargo worker ran. There were only two profiles, the test deliberately aligned calls to clicks, and host load fluctuated substantially. The results establish that T3 kept working during sharing. They do not establish faster or equivalent latency. [Timing, overlaps and write isolation](browser/README.md)

## Reproduce

The measurements above used the [large-Cargo worker](https://github.com/MrFruitDude/anton-worktrees/tree/43cec5ecad9e812b1bef3e33f1fa980f7e661425) and, where applicable, the [4 MiB control](https://github.com/MrFruitDude/anton-worktrees/tree/0cf9d604ae6c8c76912ee19535a933694e8559e6). Build each with `cargo build --locked --release`. The raw runs name both executable hashes. The [experimental install guide](https://github.com/MrFruitDude/anton-worktrees/blob/experiment/btrfs-large-cargo-windows/docs/experimental-cargo.md) covers unattended operation.

Use a Linux KVM host and an idle Rust worktree family with matching large Rust artifacts. The sampler only reads that family. Supply an empty export directory and a separate directory with space for disposable guest images. The exact corpus depends on the compiler and build flags. The runner verifies every exported digest against the manifest before it boots the guest.

```sh
python3 bench/cargo-outputs/large/inventory_large.py "$REPO" "$INVENTORY" --sample-dir "$SAMPLES"
python3 bench/cargo-outputs/large/device.py --bench bench --baseline stock --worktrees 12 \
  --cache cold --control "$CONTROL" --candidate "$CANDIDATE" --samples "$SAMPLES" \
  --inventory "$INVENTORY" --kernel "$KERNEL" --qemu "$QEMU" --bios-dir "$BIOS" \
  --scratch "$SCRATCH" --output "$RESULT"
```

To build the four modern samples from source, use `python3 build_samples.py "$ANTON_SOURCE" "$SAMPLES" "$INVENTORY" --scratch "$SCRATCH"` from this directory with Cargo 1.100.1, a populated Cargo dependency cache and a new export directory. Supply those outputs to the same guest runner.

Use `--cache warm` for maintenance immediately after writing. Use `--baseline control` for the older file-size cutoff.

A separate Linux feasibility test checked whether both files were already in memory before comparing a range. On a partly cached pair it shared the first 4 MiB and avoided 16.01 MiB of process storage reads. The rest of the pair remained independent on disk. [Page-cache experiment](residency/README.md)
