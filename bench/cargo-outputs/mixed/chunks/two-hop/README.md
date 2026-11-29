# Two references per block

Twelve Git worktrees held 1,480 Rust build artifacts from the mixed corpus. Each tree had its own writable Cargo output directory. Allowing a compressed block to reference an earlier block that itself uses a reference brought the archive file down to **77,833,562 bytes** from 88,266,513. All 1,480 complete files and 1,024 independent byte ranges matched the originals.

To try it on Linux, run the self-contained [two-worktree demo](../demo/README.md). It builds the Rust tools, edits a file, checkpoints it, and reopens both worktrees in temporary storage.

| Btrfs occupied space | Native files | Archive and writable layers | Reduction |
| --- | ---: | ---: | ---: |
| Fresh worktrees | 850.74 MB | 76.28 MB | 11.15× |
| One single-byte edit in each worktree | 850.74 MB | 77.84 MB | 10.93× |
| 165 files edited by one byte each | 850.74 MB | 155.07 MB | 5.49× |

Both trial orders produced the same occupied bytes in all six cells. The two archive runs used the initial and final reader binaries. Git saw every tracked edit. Verification checked the contents of all 1,480 artifacts after each phase and again when the private writable layers were reattached. The larger edited footprint came from OverlayFS copying whole files into those layers. [Archive measured first](capacity.json) · [Native files measured first](reverse-capacity.json)

![Storage reductions after zero, 12 and 165 edited Cargo artifacts](capacity.png)

## Reopening edited worktrees

Once every client closed the original mounts, a Rust checkpoint recorded the 165 one-byte edits in a 10,141-byte sidecar. The new mount served the archive and the sidecar through the original file names. All 12 worktrees reopened for further independent writes. At that point they occupied **76.29 MB**, including all writable layers. A Rust compiler linked and ran a program from one of the mounted libraries. Verification checked all 1,480 files before and after another edit and reattachment. Starting the checked filesystem took 373 ms and attaching its 12 writable layers took another 75 ms. This test covered equal-length content changes and required a quiet handoff. [Mount, restoration costs and scope](../upper-checkpoint/README.md)

![The edited Cargo outputs occupied 155.1 MB before checkpointing and 76.3 MB when reopened](checkpoint.png)

The 165 edits above were deliberate one-byte changes. A separate replay selected **101 actual library and metadata replacements** observed at the same path and size across the 12 worktrees. Their full files held 270.20 MB. A 123,120-byte sidecar stored the differences. The native worktrees with those replacements occupied 850.74 MB in the matched Btrfs capacity test. The mounted checkpoint and its empty writable layers occupied 76.29 MB. Both arms passed all 1,480 content hashes and 12 Git status checks. The replay covers equal-size replacements. Across 66 pairs of worktree snapshots, 594 same-path differences changed length and 4,126 paths appeared on only one side. [Actual replacement selection, costs and checks](../recorded-replacements/README.md)

## How it works

The writer considers up to two directly decodable donors and two single-reference donors. A two-reference candidate must beat a directly decodable or single-reference choice by at least 49 bytes after accounting for its index entry. A read can decode at most three blocks along a chain. Of 50,617 distinct blocks in this corpus, 20,312 used a two-reference chain. The decoder checks that references go backwards, limits their depth and rejects a three-block chain if any block is larger than 1 MiB. It continues to read version 3. If a new archive needs no second reference, the writer emits version 3 and the old reader can still open it.

On one shared Linux host the first two-hop encode took 237 seconds wall and 191 seconds CPU. The portable one-hop run took 175 and 127 seconds. Direct 4 KiB warm range reads took 36 µs median and 104 µs p95 with two hops, versus 30 µs median and 72 µs p95 with one. These were separate trials on the same mixed corpus. Repeated reads already in the kernel page cache follow a different path. [One-hop run](../portable/linux-results.json)

Each native and mounted arm used the same minimal Git scaffold and the observed Cargo files. Only the ignored `target/` subtree was mounted. The stock arm has ordinary files. The candidate includes the archive, private OverlayFS upper and work directories, and Git administration. Each snapshot was reserialized into a fresh Btrfs image at zstd level 3. Data blocks were counted once and metadata/system blocks twice. The volume numbers reflect a capacity comparison after the indicated mutations. Compiling this archive, mounting it or copying a file up can take time. The study measures a prototype separate from the released worker.

## Reproduce

Prepare the source in a new directory. The archive CLI builds on Linux and macOS. Linux FUSE and OverlayFS are required for the mounted capacity comparison. The format experiment applies to the published [portable crate](../portable/README.md) and [mount](../mount/README.md). Use a manifest created by the [Cargo inventory](../../inventory.py), a matching native toolchain for compiler checks, and disposable local space.

```sh
sh prepare.sh "$SCRATCH/two-hop-source"
cargo build --release --locked --manifest-path "$SCRATCH/two-hop-source/Cargo.toml"
cargo build --release --locked --manifest-path "$SCRATCH/two-hop-source/mount/Cargo.toml"
tool="$SCRATCH/two-hop-source/target/release/anton-chunk-study"
mount_tool="$SCRATCH/two-hop-source/mount/target/release/anton-chunk-mount"
python3 trial.py --tool "$tool" --inventory "$MANIFEST" \
  --archive "$SCRATCH/builds.pack" --result "$SCRATCH/pack.json"
python3 ../capacity/compare.py --archive "$SCRATCH/builds.pack" --inventory "$MANIFEST" \
  --mount-binary "$mount_tool" --scratch "$SCRATCH" --output "$SCRATCH/capacity.json"
```

Apple Silicon and Linux generated identical archives on a mixed 447,750-byte fixture with 18 two-hop blocks and read each other’s output. The final source also repacked the entire Linux corpus to the identical SHA-256. [Native cross-platform tests](mac/README.md) · [Final pack and verification](final.json)

The [original run](result.json) used the same gear boundaries, donor selection, and zstd settings as the final build. The final build adds the 1 MiB limit for two-hop blocks and writes the older footer when an archive has no second reference. [Format checks](final-controls.json) · [Working-tree capacity methodology](../capacity/README.md)
