# Metadata for compacted checkpoint files

The research checkpoint CLI on main includes `pack-metadata`. Use it to retain supported metadata when an edited file reuses another archived artifact. It also captures [metadata-only copy-ups](../../base-edit-metadata/touch/README.md). The [two-worktree demo](../../demo/README.md) runs without a private corpus. The historical patches below reproduce the original comparisons at their pinned revisions.


The opt-in V4 prototype restored **mode `0640`, owner and group, exact nanosecond mtime, and an empty xattr list** on the compacted file through ordinary OverlayFS paths. The strict two-worktree view matched all 19 expected paths on initial mount and reattach. Native entries retained their verified bytes and metadata, including three one-sided Cargo changes. The old generation reopened unchanged. See [raw result](result.json) and the [original namespace experiment](../README.md).

| Single edited file | V2 recipes | V4 recipes and metadata |
|---|---:|---:|
| Sidecar bytes | 166 | 184 |
| File allocation on ext4 | 4,096 | 4,096 |
| Median pack wall time | 38.30 ms | 37.85 ms |

The two pack commands ran in alternating order with seven samples each. This small trial did not resolve separate metadata overhead. The V4 mount became ready in about 20 ms in both opens. The compacted file's atime, ctime and reported block count differed from its native upper. The native view reported birthtime and the compacted view did not. Inode and device numbers happened to match through OverlayFS. The format does not capture identity, those times, or physical allocation.

## Metadata with peer reuse

The combined prototype used V5 to reuse archived peer bytes for all 155 recorded resizes. It compared each compacted file's mode, UID, GID, nanosecond mtime, size, SHA-256 and empty xattr list against the original detached upper. Both initial mount and reattach verified all 1,480 paths and native Git status in 12 worktrees. The existing V3 arm reproduced its prior sidecar digest.

| Matched recorded corpus | V3 peers | V5 peers and metadata |
|---|---:|---:|
| Sidecar bytes | 8,756 | 11,546 |
| Occupied Btrfs bytes | 76,251,136 | 76,251,136 |
| Pack wall / process CPU | 7.85 / 7.82 s | 8.80 / 8.08 s |
| Full mounted read and verification | 10.96 s | 10.98 s |

V5 added 2,790 sidecar bytes with the same occupied capacity in the matched offline Btrfs images. The one-pass timing includes host I/O variation. The V5 reopened full read took 11.14 s. A separate V5 sidecar mixed one peer and one novel recipe, with both mounted paths verified. An all-novel invocation produced the same bytes as forced V4. See [peer trial](peer-result.json) and [compatibility rerun](compatibility-result.json).

## Scope

`pack-v4` retains V2 byte recipes and adds 18 bytes per edited file inside the checked sidecar. Each little-endian record holds two permission bytes, 32-bit UID and GID, and 64-bit nanoseconds since the Unix epoch. The new reader accepts V1, V2 and V3. Older readers reject V4. Default pack selection stays the same. The V4 mount leaves unchanged archive paths and directories at their synthetic attributes, and materialized V4 restore applies metadata on supported edits.

Only single-link regular files with ordinary owner-readable permission bits, mapped effective ownership and an mtime through `i64::MAX` nanoseconds are eligible. The workflow checks for an empty xattr list through the old merged file before staging. The packer rejects private xattrs and ACLs on the staged file while accepting its established OverlayFS bookkeeping fields. Unsupported inputs stay in the native upper. The lower still mounts read-only, noexec, nosuid and nodev, including when it reports a file's original mode. For V4 entries, `listxattr` reports an empty list and querying a missing xattr returns `ENODATA`.

The proof checked ordinary mounted reads of V1, V2 and V3 sidecars, V4 native materialization, and rejection of private xattrs, special mode bits, unreadable modes, pre-epoch mtime, hardlinks and symlinks. Decoder controls recomputed the outer checksum after changing UID, GID, mode or mtime to an unsupported value and verified that restore refused each entry.

## Reproduction

The [combined integration patch](metadata-v5.patch) applies to `9ece721`. The [earlier V4-only patch](metadata-v4.patch) reproduces the original single-file result. Apply one patch and build the checkpoint crate in an isolated copy. Use the same V5 tools and private inventory as the [namespace experiment](../README.md). The source build did not alter the archive format or installed worker.

```sh
# From a disposable checkout at 9ece721
git apply "$METADATA_V4_PATCH"
cargo test --locked --release --manifest-path bench/cargo-outputs/mixed/chunks/upper-checkpoint/Cargo.toml
cargo build --locked --release --manifest-path bench/cargo-outputs/mixed/chunks/upper-checkpoint/Cargo.toml

# From this experiment directory, with paths to the resulting binaries
python3 -B verify.py \
  --inventory "$PINNED_INVENTORY" --base-packer "$V5_PACKER" \
  --base-mount "$V5_MOUNT" --tool "$CHECKPOINT_PACKER" \
  --mount-binary "$CHECKPOINT_MOUNT" --scratch "$SCRATCH" \
  --output "$SCRATCH/metadata-v4-result.json"

# With the combined patch, compare V3 and V5 on the archived corpus
python3 -B verify_peers.py \
  --inventory "$PINNED_INVENTORY" --archive "$V5_BASE" \
  --base-mount "$V5_MOUNT" --tool "$CHECKPOINT_PACKER" \
  --mount-binary "$CHECKPOINT_MOUNT" --scratch "$SCRATCH" \
  --output "$SCRATCH/metadata-v5-result.json"
```
