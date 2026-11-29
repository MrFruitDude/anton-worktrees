# Building a Rust dependency once across worktrees

Sixteen Git worktrees each built and ran a release application linked to `zerocopy 0.8.66`, the Rust dependency found among this project's large repeated build outputs. Preparing the dependency once and giving every worktree its own copy-on-write files used **11.34× less whole-volume storage on Linux Btrfs and 11.26× less on macOS APFS**. At twelve worktrees the ratios were 8.94–8.95× and 8.87×, respectively. The comparison includes preparation, the seed, source, registry inputs, all final targets and filesystem metadata.

![Retained storage and elapsed time for 16 ordinary Rust release builds on Btrfs and APFS](sixteen-builds.png)

| 16 complete builds | Disk retained | Elapsed time | Data-device reads | Data-device writes |
|---|---:|---:|---:|---:|
| Linux stock Cargo | 525.0–525.1 MB | 48.7–54.3 s | 0 | 530.2–530.4 MB |
| Linux private dependency seed | 46.3 MB | 6.4–7.5 s | 249.6 MB | 49.6–49.8 MB |
| Linux sccache 0.20.1 | 533.0–533.1 MB | 14.8–16.8 s | 0 | 536.0–536.1 MB |
| Mac stock Cargo | 504.0 MB | 34.3–34.9 s | 17.4 MB | 524.5–524.6 MB |
| Mac private dependency seed | 44.8 MB | 4.4–4.5 s | 98.3 MB | 53.2 MB |

Each platform used two reversed pairs on fresh volumes. Linux sccache ran twice separately with its local disk cache on the measured volume, recorded 15 Rust hits and one miss per run, and included server startup and shutdown. Total virtual-device bytes fell about 44% on Btrfs and 72% on APFS against stock. Both prototypes read more bytes. Process CPU for dependency preparation, clones and app builds fell from 48.0–50.8 s to 5.3–6.0 s on Linux and from 34.6–35.2 s to 4.7 s on the Mac. Each application had a private output and returned the expected value. These are build timings on a duplicate-heavy fixture. Git checkout and T3 thread navigation have separate benchmarks. [Btrfs trials](device/zerocopy/worktrees-16/result.json) · [APFS trials](mac/zerocopy/trial16.json) · [Linux compiler-cache control](device/zerocopy/sccache/result.json)

All 16-worktree Btrfs routes yielded the same library SHA-256. On APFS a separate same-path test found matching library, metadata and executable hashes in two stock runs and one seeded run. The image driver registered a 4 MiB uncached read and zero writes in a separate positive control. The Mac trials used Cargo 1.93.0 and the Linux trials used 1.100.1. [Same-path builds](mac/zerocopy/same-path-control.json) · [APFS counter control](mac/zerocopy/read-control.json) · [Twelve-worktree Mac trials](mac/zerocopy/trial.json)

## Packaged T3

In packaged T3 on an M1 Mac mini, the first checkout was cold and its three repeats used the native T3 cache in every arm. Four real checkouts, builds and app launches took 3.65 and 3.80 seconds with a private dependency seed, versus 11.27 and 9.73 seconds with stock Cargo. The first seeded worktree was slower in one pair. Subsequent worktrees reached runnable in 0.31–0.36 seconds versus 2.40–2.64 seconds. [Paired T3 results and chart](t3-native-mac/README.md)

## Two-worktree comparison

A second Linux worktree built in **78 to 91 ms** from the private cache, including cloning. Stock Cargo took 2,744 to 2,923 ms and sccache took 609 to 621 ms. [Raw host comparison](zerocopy-control.json)

| Linux Btrfs, two release builds | First trial | Reversed trial |
|---|---:|---:|
| Stock Cargo | 5.80 s | 5.82 s |
| sccache 0.20.1 | 3.91 s | 3.91 s |
| Private dependency cache, including preparation | 3.18 s | 3.05 s |

Each arm started with a fresh Cargo home and two independent Git worktrees. The seed contained only the selected registry dependency and its Cargo intermediates. Each worktree received private inodes and compiled its own application through ordinary Cargo. The sccache arms used a fresh local cache, recorded a Rust hit in each trial and excluded daemon startup from the timer. Both worktrees returned their own expected values after concurrent edits. Cleaning one left the other runnable. The debug and release libraries occupied 14.7 and 15.6 MB of logical data per file. [Debug and release controls](zerocopy.json) · [Cargo runner](zerocopy_trial.py) · [sccache comparison](zerocopy_control.py)

## Smaller dependency across platforms

![Both builds on Linux Btrfs and macOS APFS, with the cost of preparing and cloning the dependency included](two-builds.png)

With the locked registry crate `memchr 2.8.3`, the second Linux build took 96 to 97 ms including the clone, versus 175 to 176 ms for sccache and 449 to 455 ms for stock Cargo. The M1 Mac mini completed both builds in 617 to 667 ms including preparation and cloning, versus 812 to 1,071 ms for stock Cargo. These are two reversed trials per platform. APFS reported the same clone ID and distinct inodes for the dependency copies. [Linux comparator, CPU and method](sccache/README.md) · [Apple Silicon observations](mac/trial.json) · [Mac runner](mac/cache_trial_mac.py)

Using Cargo's shared mutable build directory failed the isolation check on both operating systems. After two simultaneous source edits, both executables printed the same worktree's value. Giving each worktree its own copy of the dependency cache preserved both edits and kept the other build fresh after `cargo clean`. [Linux controls](registry.json) · [Cargo build directory semantics](https://doc.rust-lang.org/cargo/reference/build-cache.html)

## Twelve complete release builds on Btrfs

Twelve ordinary Cargo builds retained **395.2 to 395.3 MB with stock Cargo and 44.2 MB with the private cache**, including the seed, registry, Git, worktrees, all final targets and filesystem metadata above the empty-volume baseline. That is **8.9×**. Both reversed pairs used fresh, uncompressed Btrfs data disks. Stock builds took 41.9 to 44.9 s. Building the dependency once and then compiling all twelve private applications took 6.0 to 8.0 s, including preparation.

Stock wrote 399.2 to 399.6 MB and recorded zero data-device reads. The private-cache route wrote 46.9 MB and read 187.2 MB. Combined data-device traffic fell about 41%. The compiler and system tools ran from a separate boot disk. All twelve applications ran correctly in each trial. All prepared dependency files had matching bytes, separate inodes and shared extents. These trials cover the small release application linked to the 15.6 MB library. [Complete device runs](device/zerocopy/result.json)

## Disk and compatibility

* On four ordinary Btrfs worktrees with `memchr`, data-device writes fell from 61.7 to 49.2 MB in two reversed pairs. Each seeded first build also read 2,654,208 bytes from the device. Stock first builds recorded zero device reads. Combined traffic fell about 3% at four worktrees. At two worktrees its direction varied. Separate checks charged preparation, clones, native builds, simultaneous edits and cleanup. Matching hash and extent checks recorded zero additional device traffic. These are guest disk counters. [Phase-by-phase results](device/fair-result.json) · [Earlier whole-window controls](device/result.json)
* The seeded app, metadata and library matched repeated stock build hashes for the baseline, feature changes and changed compiler flags. Replacing the registry dependency with a local package produced the correct new executable in all three arms. The local replacement's library hash varied across the two stock builds as well. [Byte comparisons and freshness](parity.json) · [Runner](invalidation.py)
* Copying a dependency from a previous ordinary build also worked on the measured fixture, and includes the cost of identifying and validating four artifacts. A damaged donor library still looked fresh to Cargo and rustc rejected it. An automatic implementation needs a way to establish that cached output came from a trusted build. Current release packages share equal bytes in existing outputs through the kernel. The build-time prototype is separate. [After-build trials and donor control](after-build/README.md)

A separate build-script control showed exactly why unrestricted reuse changes behavior. A vendored Rust dependency recorded Cargo's output directory in its library. Stock Cargo returned the destination worktree's path. The cloned library returned the seed's path, even though Cargo reported the dependency fresh. The control that detected the custom build script and let Cargo rebuild locally returned the expected path. In the same fixture, sccache missed the cache in both worktrees and produced the correct worktree-specific paths. This limits automatic reuse of arbitrary Cargo intermediates. [Compiler-cache control](sccache-path/README.md) [Control and measured fallback](relocation.json) · [Reproduce](relocation.py)

A subsequent Linux prototype waited for sccache itself to decide which Rust builds were reusable. It restored two compiled objects from verified, sealed copies on Btrfs. Median warm builds improved in both reversed pairs. Paying for the first restore and creating the sealed copies made the first four hits slower in both pairs. The path-sensitive builds compiled normally and reported each worktree’s own output path. [Verified compiler-cache integration](sccache-reflink/README.md)

On an M1 Mac, macOS also mounted one compressed APFS image twice with independently writable disk-image shadows. The tested app and Git checks passed. The image and its two shadows reached 39.00 MB, compared with 15.42 MB for two ordinary APFS clones and their donor. The first image attach took 4.19 seconds. [Native Mac image comparison and accounting boundaries](mac/shadows/README.md)

## Reproduce

Use a disposable directory on Btrfs and a local registry cache containing the locked crate archives. Set `CARGO` to the compiler toolchain's Cargo executable and `REGISTRY_HOME` to the existing Cargo home. The runners copy registry inputs into a temporary home. From this directory run

```sh
python3 cache_trial.py --cargo "$CARGO" --registry-home "$REGISTRY_HOME" --parent "$SCRATCH" --output memchr-new.json
python3 zerocopy_trial.py --cargo "$CARGO" --registry-home "$REGISTRY_HOME" --lock ../../../Cargo.lock --parent "$SCRATCH" --output zerocopy-new.json
python3 zerocopy_control.py --cargo "$CARGO" --sccache "$SCCACHE" --registry-home "$REGISTRY_HOME" --lock ../../../Cargo.lock --parent "$SCRATCH" --output comparator-new.json
python3 invalidation.py --cargo "$CARGO" --registry-home "$REGISTRY_HOME" --parent "$SCRATCH" --output parity-new.json
```

The Mac runner accepts the same arguments as `cache_trial.py`. Linux used Cargo 1.100.1 and macOS used Cargo 1.93.0. The [sccache run instructions](sccache/README.md) identify the official comparator binary. The [device runner](device/fair_trial.py) takes an offline registry, GCC and Rust toolchain, a KVM-capable Linux host, guest kernel, QEMU and BIOS directory. Its packaged copy resolves the import path from this repository. [Chart source](plot.py)

The sccache and after-build comparison scripts create disposable fixtures under their own directories, so run those from a checkout on Btrfs. Published JSON substitutes placeholders for private temporary paths. The device runners use repository-relative imports and an explicit scratch directory. [Original and published hashes](provenance.json)

For the sixteen-worktree Btrfs runs, pass a fresh scratch file as `--boot-cache` to `device/fair_trial.py` to prepare the disposable ext4 compiler image. Pass that file as `--boot` to the [16-tree runner](device/zerocopy/worktrees-16/zero_device.py). On macOS, the [image runner](mac/zerocopy/zerocopy_apfs.py) takes `--count 12` or `--count 16`. Prepare its private registry inputs with `registry_files` in [the host runner](zerocopy_trial.py). [Chart source](plot_volumes.py)
