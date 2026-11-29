# Quiescent Cargo upper-layer checkpoint

On Linux, `anton-checkpoint-mount ARCHIVE CHECKPOINT EMPTY_MOUNT SOCKET --base-metadata FILE` restores the captured modes and mtimes for unchanged files and projected directories and the checkpoint's current attributes for edited files. Capture the base sidecar in the source account with `anton-checkpoint capture-base-metadata BASE NEW_METADATA TREE [TREE ...]`. The original [Python format writer](../metadata/capture.py) also produces the sidecar. The checkpoint must contain attributes for each edit. The reader checks both sidecars against the same verified archive digest. Legacy content-only checkpoints retain their ordinary mount command.

`pack-metadata` also accepts a copy-up created by chmod or touch. It checks every byte against the original file and writes the edited attributes with a reference to that file in the immutable archive. The original upper can be retired after a verified handoff. For independent worktrees and compiler inputs, see the [reproducible two-worktree demo](../demo/README.md), [base metadata qualification](../base-edit-metadata/README.md) and [metadata-only copy-up measurements](../base-edit-metadata/touch/README.md).

This scratch experiment replays the existing native OverlayFS/FUSE capacity study on 12 disposable Git worktrees. It replays the same 1,480 artifacts and 165 one-byte edits against the V3 one-hop base and the pinned V5 two-hop base. V5 archive opens enforce the existing donor-depth limit of two and 1 MiB raw-block bound within any depth-two chain. V3 keeps its depth limit of one. The harness pins the archive and inventory SHA-256, reproduces the earlier edited-path digest, verifies all 1,480 mounted paths, unmounts each private overlay, and waits for the lower daemon to exit before checkpointing.

The Rust CLI keeps coalesced byte spans in a sidecar keyed by archive index. Its header binds the entire base archive SHA-256. Each edited item stores its final hash and fixed size, and the sidecar ends in a digest. The packer compares complete bytes for each native copy-up, verifies the expected before and after hashes, rejects unexpected files, writes to a temporary file, syncs, and publishes without replacing an existing checkpoint. The reader checks ordered distinct items, span bounds, trailing bytes and sidecar integrity. The harness tests rejection of a corrupted digest, a foreign base digest, and a rehashed out-of-bounds span.

The offline reader verifies all 1,480 complete file hashes and validates both the changed boundary and 1,024 random 4 KiB ranges against native uppers. All changed files are reconstructed. A second run removes the original native uppers from the disposable fixture and rematerializes the edited files from the base interleaved with the sidecar, without the FUSE daemon. Reconstructed native files are hashed again against the edited fixture's expected hashes.

These measurements use the original same-size regular-file checkpoint. The current reader and writer also support resized content. Additions, deletions, OverlayFS whiteouts, user metadata changes, open writers, and crash-atomic replacement of a mounted overlay are outside scope. Live writes require native staging and retain copy-up costs. An exited daemon did not prevent offline recovery from the archive and sidecar. The study does not restore service for existing open kernel handles or keep a live mount usable through daemon failure.

Use the optional `--block-cache` mount flag for repeated reads across worktrees. `--decode-stats` exposes decoded-block counters. [Workload, memory cost and measured limits](../t3-compiler/block-cache/README.md)

## Measurements

The actual two-hop archive plus checkpoint and fixture metadata occupied **76.23 MB** after retiring native uppers, against **850.74 MB** for the full native stock fixture under the same compressed Btrfs sizing method. That is **11.16×** less occupied storage at the quiescent checkpoint. The corresponding edited working store still occupied **155.07 MB** with native copy-ups. [Stock control](../capacity/reverse.json)

| Storage or work | V3 one-hop | V5 two-hop |
| --- | ---: | ---: |
| Original native copy-up payloads | 235,129,884 logical B | 235,129,884 logical B |
| Native upper allocation on ext4 | 235,708,416 B | 235,716,608 B |
| Sidecar allocation on ext4 | 12,288 B | 12,288 B |
| Btrfs sizing before edits | 86,573,056 B | 76,181,504 B |
| Btrfs sizing with edited native uppers | 165,523,456 B | 155,066,368 B |
| Btrfs sizing with uppers and sidecar | 165,535,744 B | 155,111,424 B |
| Btrfs sizing after retiring native uppers | 86,618,112 B | 76,226,560 B |
| Ext4 store during checkpoint, including archive and uppers | 324,886,528 B | 314,462,208 B |
| Peak observed ext4 store with a second native reconstruction | 560,545,792 B | 550,121,472 B |
| Rehydrated native files alone on ext4 | 235,659,264 B | 235,659,264 B |
| Checkpoint pack wall / CPU | 4.47 / 3.22 s | 3.36 / 3.35 s |
| Full verification and first reconstruction wall / CPU | 58.16 / 20.51 s | 25.56 / 21.79 s |
| Restoration after retiring originals wall / CPU | 16.29 / 2.18 s | 5.07 / 2.27 s |

Both sidecars stored 165 changed payload bytes in 10,141 logical bytes including metadata. Pack scans all 235.13 MB of native edited files. Timings are single runs on a shared host and do not establish a V3-to-V5 speed comparison. A periodic checkpoint would repeat the full comparison on the current supported edited files. The study did not benchmark a checkpoint schedule.

The occupied Btrfs numbers are offline sizing images made with the prior capacity harness, using Zstd level 3, data SINGLE and metadata DUP. The ext4 figures use host file block counts for the working store and optional concurrent rehydration. Temporary Btrfs measurement-image allocations are lab instrumentation outside the ext4 working-store peak. The read-only source archive stayed outside the ext4 store and the reproduction included a private archive copy within the store. While live native writers need their upper files, the checkpoint adds its own small allocation. The storage reduction applies after the uppers are retired at a quiescent checkpoint. A subsequent native restore allocates the full edited files again.

## Remounting the edited V5 checkpoint

An explicit read-only FUSE lower exposes the base and sidecar together. The probe stopped the original overlays and lower, deleted the disposable native uppers, and reopened all 12 ordinary writable overlays with empty private uppers. It did not use rehydrated native files for this handoff. All 1,480 file hashes and all 12 Git statuses matched. An unaligned 4 KiB read crossing a page boundary matched mmap and the file's expected hash. Host rustc 1.99.1 linked an ordinary `--extern zerocopy=...` consumer using the unmodified release library through a merged worktree and the executable printed `98`.

| Remount observation | Value |
| --- | ---: |
| FUSE ready, including base digest | 372.8 ms |
| Attach all 12 writable overlays | 75.1 ms |
| First post-mount cross-page 4 KiB read | 320.4 µs |
| Warm repeated same range p50 / p95 | 6.30 / 7.15 µs |
| First full mounted hash and Git verification | 10.77 s |
| Btrfs occupied, all layers with empty uppers | 76,292,096 B |
| Btrfs occupied after one additional private native write | 76,414,976 B |

The remounted fixture with all layers measured **11.15×** smaller than the same-method native stock fixture. The additional one-byte edit copied up a full 396,834-byte artifact into only one native upper. It persisted after reattaching the overlays. The sibling and checkpoint lower kept their earlier hashes, all 1,480 hashes and Git statuses passed again, and the daemon recorded zero decode errors. Measurements are from one trial and the first post-mount read did not force a device-cold cache.

This handoff requires all clients and handles to be quiescent and all old overlays to be unmounted. The mount command starts an independent daemon for reads. An unexpected daemon exit can make live mounts unusable, and a successful offline remount does not rescue old open handles. The prototype has no default activation or live cutover. [Raw remount observations](v5-mount-result.json)

## Reproduction

Build the Rust CLI with the same pinned dependency manifest and system Zstd. Use a private scratch directory on a Linux filesystem with enough room for the native copy-ups, restored files, and temporary Btrfs sizing images.

```sh
scratch=$(mktemp -d)
mkdir "$scratch/tmp"
TMPDIR="$scratch/tmp" CARGO_TARGET_DIR="$scratch/target" ZSTD_SYS_USE_PKG_CONFIG=1 \
  cargo build --release --offline --locked
```

`replay.py` accepts the original pinned inventory, V3 or V5 archive and its SHA-256, compatible archived-artifact FUSE binary, this checkpoint tool, and the prior OverlayFS capacity harness `compare.py`. Pass `--checkpoint-mount-binary` to include the quiescent remount. It creates a private user and mount namespace before mounting. The CLI can also run without FUSE against an already-quiescent matching layer:

```sh
anton-chunk-study pack BASE_ARCHIVE LAYERS EXPECTED NEW_SIDECAR
anton-chunk-study verify-restore BASE_ARCHIVE SIDECAR LAYERS EXPECTED NEW_STAGING
anton-chunk-study restore BASE_ARCHIVE SIDECAR NEW_STAGING
anton-chunk-study restore-all BASE_ARCHIVE SIDECAR NEW_STAGING
anton-checkpoint-mount BASE_ARCHIVE SIDECAR EMPTY_MOUNT TELEMETRY_SOCKET --no-open
```

The expected file is a JSON array with `path`, `before` and `after` SHA-256, and `bytes` for the original length. Include `after_bytes` when the final length differs. `restore` writes edited files and `restore-all` writes every artifact. The native layers use `upper-NN/` roots that correspond to `tree-NN/target/` in the archive. The fixture uses fresh destination directories. Individual native files are published atomically, and a failed multi-file restore can leave a partial private destination.

`pack` uses a whole archived file when its bytes equal the updated file. Otherwise resized files use base ranges and literals. To reproduce the earlier range-and-literal benchmark, run `anton-chunk-study pack-v2 BASE_ARCHIVE LAYERS EXPECTED NEW_SIDECAR`. The same reader accepts all three sidecar versions. [Recorded resize measurements](../recorded-resizes/README.md)

[V3 raw observations](v3-result.json) · [V5 raw observations](v5-result.json) · [V3 base recheck using the final reader](v3-base-recheck.json)

## Preserve metadata of eligible edited files

Use `pack-metadata BASE LAYERS EXPECTED NEW_SIDECAR` on detached, quiescent uppers to record regular-file permissions, the current account's UID/GID and nanosecond modification times. The lower can answer ordinary xattr queries for supported files with no visible xattrs. The writer uses V5 when a file can reuse another archived file and V4 for recipes alone. The reader opens earlier sidecars. Unchanged base entries still have synthetic attributes. A metadata-only edit, unsupported owner or private xattr needs its native upper. [Measurements and compatibility](../path-changes/metadata/README.md)
