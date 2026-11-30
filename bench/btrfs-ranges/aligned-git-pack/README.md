# Sharing Git object data with checked-out files

In this Rust experiment, the same physical disk pages can back a Git object pack and ordinary, independently writable worktree files. On a binary fixture with twelve linked worktrees, the whole Btrfs volume fell from **118.00 MB with stock Git to 9.79 MB**. Sharing only between worktrees used **17.11 MB**. All three measurements include the Git objects, source checkout, and filesystem metadata. [Capacity trials](capacity.md)

![Whole-volume allocation for binary assets, selected TypeScript files, and the complete T3 source tree](capacity.png)

On the **complete 6,001-file T3 source tree**, selecting incompressible objects found just one eligible font. With twelve worktrees the hybrid used slightly more space than ordinary sharing. With transparent zstd compression and four linked worktrees, aligning all 230 blobs of at least 64 KiB saved a further **4.13 MB**, while adding **45.59 MB of device writes**. The choice of files and the underlying filesystem matter. [Complete source inventory and tail controls](public-corpus/README.md) · [Compressed full-source results](fs-compression/full/README.md)

A newer Rust writer builds the pack from the checkout's existing blocks. In two trials on the complete compressed T3 source, this reduced whole-volume allocation from about **135.1 to 120.6 MB** versus ordinary worktree sharing. Cold working-file reads matched ordinary sharing on eight large TypeScript files. Cold Git reads of the same eight objects grew from **5 to 231 device operations**. [Chart, device counters and packaged T3](fs-compression/direction.md) · [Staged pack verification](fs-compression/readback.md)

The Linux consumer can also compare pages across related revisions at the same path. A separate experiment preserved native Git deltas while sharing changed binary versions. On APFS, the same-offset pack experiment saved 24 KiB on a WebAssembly binary and increased retained storage on four TypeScript files. [Related checkout edits](related/README.md) · [Reachable binary deltas](revisions/README.md) · [Existing pack transformation](transform/README.md) · [APFS allocation](apfs/README.md) · [Rust writer on macOS and Linux](mac-writer/README.md)

## How the format works

The writer emits standard Git SHA-1 pack version 2. Each selected blob uses a zlib stream. Empty DEFLATE blocks align up to 60 KiB of actual file bytes to 4 KiB boundaries in both the pack and the worktree. Git decodes the stream normally. Linux Btrfs can compare the aligned ranges under its own locks and share matching bytes. Applications open ordinary files. Subsequent edits use the filesystem's native copy-on-write behavior. [Git pack format](https://git-scm.com/docs/gitformat-pack) · [DEFLATE stored blocks](https://www.rfc-editor.org/rfc/rfc1951#section-3.2.4)

The optional delta encoding puts those bytes in a separate base object. The tracked blob uses a standard Git delta that copies the original bytes from that base. On eight large TypeScript files, a normal protocol-v2 clone from this repository sent the **exact same 968,896-byte pack as stock Git**. The straightforward aligned representation sent 7,484,494 bytes. Native Git had to construct the outbound representation. Default fsck reported eight dangling base objects, and garbage collection could discard or repack them. [Transfer and device measurements](fs-compression/README.md) · [Native macOS garbage collection](portability/delta/README.md)

## Build and verify

The first research release includes downloadable tools for Linux and macOS on Intel and ARM64. Using the released RC6 seed with the experimental pack on twelve complete T3 source worktrees reduced retained space another **5.1%**, from 290.6 MB to 275.8 MB, with more guest device I/O. On a single WebAssembly file, T3's native macOS cache worked in all twelve repeat checkouts. The private volumes saved 4 KiB and 64 KiB in two pairs. [Download and verification](kit/README.md) · [Installed Linux seed trials](fs-compression/snapshots/README.md) · [Packaged Mac T3 trials](mac-writer/t3/README.md)

From this directory, build both tools and exercise Git's native readers.

```sh
cargo build --locked --release
python3 check.py target/release/aligned-pack
python3 check_delta.py target/release/aligned-pack
```

On Linux, pass an existing private Btrfs scratch directory to exercise discovery of 36 native worktrees, kernel byte comparisons, independent edits, malformed maps, and stale pack identities. The test creates and removes its own repository.

```sh
python3 check-sharing.py target/release/aligned-pack target/release/aligned-share "$BTRFS_SCRATCH"
```

The writer accepts a UTF-8 manifest with one lowercase SHA-1 Git blob ID, a tab, and an absolute file path per line. It verifies every blob before publishing the pack to a new filename. Use the following commands in a disposable test repository. Git installs the new pack, and the sharing tool discovers linked worktrees from Git. Existing packs and loose objects can still occupy space. The capacity harness constructs its object store explicitly.

```sh
aligned-pack --bind-map output.pack inputs.tsv > spans.tsv
pack_id=$(git index-pack --stdin --strict < output.pack | awk '{print $NF}')
pack_dir=$(git rev-parse --git-path objects/pack)
aligned-share "$pack_dir/pack-$pack_id.pack" spans.tsv .
```

Use `cargo install --locked --path .` to place the commands on PATH. Add `--delta-base` after `--bind-map` to exercise the delta encoding. Every bound map names its pack checksum. The Linux tool opens owner-controlled regular files through pinned directories, skips sparse files and symlinks, and asks Btrfs to compare up to 32 destinations per call. Its accepted-byte counter includes previously shared data. An unaligned tail can keep an old allocation alive. Native Git reads both representations on macOS. The extent-sharing command requires Linux Btrfs. [Linux sharing controls](checks/share-linux.json) · [Mac object and repack checks](portability/README.md)

These tools are separate from the installed Anton RC6 service. The binary checkout experiment saved **13.12×** in mapped data, while its fully charged lifecycle was slower than stock Git in both orders. A packaged T3 test on the eight selected source files produced shorter aggregate checkout times in both pairs. The full-source evidence and the Mac checkout comparison still leave the upstream integration open. [Binary checkout timings](checkout/README.md) · [Packaged T3 trials](fs-compression/t3/README.md) · [Project ledger](../../../WORKING-LEDGER.md)
