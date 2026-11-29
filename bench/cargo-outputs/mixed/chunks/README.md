# A seekable archive of mixed Rust build outputs

A Rust prototype packed the **2.66 GB of eligible library and metadata files from 12 actual worktrees into 119.61 MB**, including its index. Ordinary single-threaded tar with zstd level 3 used 651.83 MB. Enabling zstd's 128 MiB long-distance window reduced that to 429.45 MB. Each route recovered all 1,480 source files with matching SHA-256.

The raw-byte ratio is **22.25×**. On already compressed Btrfs, native files occupied about 890–892 MB including Git and filesystem metadata, and Anton alpha.5 retained 353 MB. An archive and writable worktrees provide different capabilities. The archive study covers file names and bytes. The packaged worker preserves ordinary files, metadata, writes and native Git. [Native comparison](../README.md)

| Archive policy | Archive size | Warm 4 KiB read median | Warm 4 KiB read p95 |
|---|---:|---:|---:|
| Whole-file sharing, zstd level 3 | 273.25 MB | 705 µs | 6,457 µs |
| Fixed 16 KiB blocks | 172.24 MB | 24 µs | 52 µs |
| Content-defined blocks, 16 KiB target | 124.14 MB | 43 µs | 86 µs |
| Content-defined blocks, 4 KiB target | 119.61 MB | 19 µs | 39 µs |
| Content-defined blocks, 64 KiB target | 136.96 MB | 136 µs | 280 µs |

The 4 KiB policy found **50,617 distinct blocks**. It converts each file to a sequence of block IDs. Identical files share the sequence too. A rolling gear hash places boundaries according to content, so a shift within a file can leave subsequent blocks reusable. Each distinct block is independently compressed with zstd or stored raw if smaller. Hashes locate candidates and a byte comparison confirms equality before reusing a block. The reader loads the index once, looks up the requested offset, and decodes only the blocks covering the requested range. [Rust source](src/main.rs)

The comparison drew 1,024 reproducible 4 KiB ranges per policy and checked every byte against the source. Immediately before timing, both ranges were read to warm their OS pages. In the 4 KiB-target run the native file's open-descriptor median was **1.04 µs**, compared with **19.19 µs** in the archive. The native read used the host Btrfs volume, and the archive was on another local volume. These are warm application-level timings. The read does not represent kernel-mounted filesystem access. The index took 15.6 ms to open in that run. No application was switched to this format. [Measured files, times, CPU and sizes](holdout.json)

The initial 4 KiB encoder took 30.5 s. The current encoder checks a repeated file against the bytes in its previous block sequence before reusing the sequence. It avoids scanning the same file again for chunk boundaries. Across two reversed pairs, packing fell from 30.5–33.1 s to 21.5–23.2 s, and process CPU fell from 30.2–30.7 to 20.4–20.5 s. All four archives had the same SHA-256. The optimized source also passed the native Apple Silicon smoke checks. [Paired encoding trials](encoder-comparison/result.json) · [Original encoder](encoder-comparison/original-encoder.patch) · [Mac confirmation](encoder-comparison/mac.json)

The size and warm-read table used the initial encoder on a shared Linux host. The prototype keeps unique raw bytes in memory to compare candidates. Across the policy sweep, peak child RSS reached about 1.04 GiB. The tar controls took 15.7–15.8 s to pack. They checked every file during a sequential replay. These are single runs per route with overlapping host activity. The size and reconstruction results are reproducible independently of timing. [Independent tar and zstd controls](tar.json)

## Sharing similar blocks

![Sizes of verified archives and encrypted restic repositories for all 1,480 files](archive-sizes.png)

A second encoder tries compressing each new block against at most two similar blocks already in the archive. References are limited to one level, so decoding a block requires at most one donor. The best measured archive occupied **88,266,513 bytes** for all 1,480 files. The complete ext4 allocation for the archive file was **88,272,896 bytes**. The matched dictionary-only archive was 109,040,467 bytes. Packing took 158 versus 80 seconds and warm 4 KiB read p95 rose from 39 to 69 µs. All content and random range checks passed. This is a read-only representation. [Dictionary sweep](dictionary/README.md) · [One-level references, CPU and storage](delta/README.md)

For context, encrypted restic repositories for the identical inputs occupied **205.78 MB with auto compression and 197.17 MB with max** on ext4. Each included a snapshot, index, config and keys and passed an authenticated pack check and complete independent restore. Restic max took 28 seconds to back up this corpus. The Rust experiment stores content and paths and offers direct range reads. [Restic comparison](restic/README.md)

Allowing a second reference cut the file to **77.83 MB**. In both trial orders, the complete 12-worktree fixture occupied 76.28 MB in compressed Btrfs images, versus 850.74 MB for the native files. It retained a 10.93× reduction after one edit per worktree and 5.49× after editing 165 artifacts. The two-hop encoder used more CPU and direct warm range reads took longer. [Writable comparison and Linux/macOS verification](two-hop/README.md)

## Using the archive from an application

The [portable Rust packer and reader](portable/README.md) build on Linux and macOS. They reproduced the 88,266,513-byte reference on Linux and emitted identical small archives on both systems. A full verification reads every file and checks it against the input manifest.

On Linux a [read-only FUSE mount](mount/README.md) served Rust libraries by their regular paths. A real Rust compiler linked a working program from a mounted library. Two OverlayFS workspaces kept writes private. On 512 repeated 4 KiB reads the optimized mount took 12.6 µs median per open, read and close, against 10.0 µs on native files. The repeated reads needed zero trips to the daemon. An uncached read failed when the daemon stopped. The mount reconstructs names and bytes with synthetic metadata and is experimental.

On macOS a [separate native disk-image test](../../build-once/mac/shadows/README.md) gave two Cargo worktrees independent writable shadows. Mount setup and space after first use both favored ordinary APFS clones on this fixture.

With all twelve Git worktrees, the archive and writable Linux layers occupied 86.57 to 86.64 MB in matched Btrfs images, versus 850.74 MB native. After 165 one-byte edits the layers held private copies of 235.13 MB of files and total storage grew to 165.52 MB. A metadata sidecar for the real files and projected directories would add 15,448 bytes to record their modes and modification times. [Whole-worktree chart and controls](capacity/README.md) · [Metadata parity](metadata/README.md)

The kernel-native EROFS control occupied 143.93 MB for the complete read-only image. In the guest, read p95 was 58 µs warm and 11.54 ms cold, compared with 61 µs and 7.08 ms on native Btrfs. Compressing just the Rust archive's index reduced the archive file to 85.38 MB and increased median warm index opening from 12.1 to 15.0 ms. [Native EROFS comparison](erofs/README.md) · [Compact index experiment](compact-index/README.md)

Across eleven different worktree paths with overlapping Rust library contents, keeping decoded chunks in a 16 MiB cache cut measured direct-I/O reads from 282–294 to 60–73 ms. The native-file control took 30–36 ms. With disjoint blocks the cache had no hits and cost time. Rereading the same mounted path normally was already served by the kernel page cache. [Measured read paths, memory and CPU](decoder-cache/README.md)

## Reproduction

Generate a local manifest with the [Cargo artifact inventory](../inventory.py). It contains file paths and expected content hashes. On a Unix-like host with Rust, run

```sh
cargo build --release --locked
tool=target/release/anton-chunk-study
"$tool" pack "$MANIFEST" "$NEW_ARCHIVE" gear 4096
"$tool" verify "$NEW_ARCHIVE" "$MANIFEST"
"$tool" read "$NEW_ARCHIVE" "$MEMBER" 0 4096 > first-page.bin
```

Names such as `tree-00/target/debug/deps/example.rlib` identify members. The read command writes just the specified bytes to standard output. An archive is published only after packing succeeds and the destination must be new. The benchmark's Linux reader opens input files without updating access time. The prototype accepts files up to 256 MiB. The sweep includes an input digest check on packing and an independent complete reconstruction and hash check on verification.

The native Apple Silicon build passed all three policies on two disposable APFS worktrees, including shifted, duplicate, random and empty files. Each policy verified nine full files and 1,024 random ranges. Fifteen direct CLI slices and failed-publication controls passed. The Linux source and binary tests also covered corruption and existing destinations. [macOS verification](mac/results.json) · [Direct Mac reads](mac/read-results.json) · [Linux smoke checks](smoke.py) · [Policy sweep](measure.py) · [tar control runner](tar_control.py)
