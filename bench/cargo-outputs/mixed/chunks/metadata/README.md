# Opt-in metadata sidecar for the Cargo archive lower

The sidecar preserves regular-file and directory modes and nanosecond mtime on the Linux read-only FUSE mount. It does not change the archive. Capture found all **1,480 files and 56 projected directories** eligible. The encoded sidecar would occupy **15,448 bytes**. The full-corpus run counted eligible metadata records. A four-file, eight-directory trial emitted and mounted an actual **208-byte** sidecar.

Each record uses two little-endian bytes for ordinary permission bits and eight for nanoseconds since the Unix epoch. The fixed 56-byte header holds the magic, two counts, one owner/group pair and the archive SHA-256. A 32-byte SHA-256 of the header and records detects sidecar corruption. The records have no names. Directory records and file records each follow the archive's sorted path order. Capture checks the archive index against the supplied paths, sizes and content hashes. The mount checks both digests, record bounds, the caller's mapped uid/gid and the directory and file counts. Use caller-owned local inputs from a quiescent tree.

Capture includes regular, single-link, readable Cargo artifacts and their projected ancestor directories. A mountable capture fails for a changed input, symlink, hard-linked file, special permission bit, any ACL or xattr, or any owner/group other than the capturing account's effective uid/gid. Metadata is bound to that account. The tested user namespace maps its uid and gid to the original account. Mixed ownership, cross-account replay, other project entries and directories outside the projection are outside scope.

The synthetic archive root uses default directory attributes. Lower atime and ctime are synthetic epoch values. Source birthtime, filesystem flags, inode numbers and directory link counts are outside scope. On copy-up, the writable filesystem owns subsequent access, change and creation times. The lower remains read-only, noexec, nosuid, nodev and noatime even when captured files have executable mode bits.

## Native Linux result

A disposable Linux user and mount namespace reproduced four file modes, eight directory modes, exact nanosecond mtimes and all four content SHA-256 hashes. The modes included read-only and executable artifacts. An owner with all effective capabilities removed changed the mode through one writable overlay. Each of two independent uppers modified private content and mtime. One also changed a directory mode and mtime. The other upper and the lower retained their original content and metadata. The archive SHA-256 remained unchanged. The lower rejected chmod and write access, and the kernel refused execution through it. All mounts were explicitly unmounted.

The controls rejected a hard link, symlink, POSIX ACL, user xattr, foreign group and special permission bit. The reader also rejected corrupted metadata, sidecars for a different archive or owner, inconsistent counts and invalid permission bits. The reports contain aggregate coverage and outcomes. Source paths, owner identifiers and timestamps stay outside version control.

## Reproduce

Build this crate and the sibling delta archive packer. Supply a local manifest from the [mixed inventory](../../inventory.py) with access to actual artifact files. The benchmark needs Linux FUSE, overlayfs, unshare, setpriv, and setfacl. Run on disposable storage.

```sh
cargo build --locked --release
cargo build --locked --release --manifest-path ../delta/Cargo.toml
python3 capture.py --inventory "$INVENTORY" --summary "$SCRATCH/coverage.json"
TMPDIR="$SCRATCH" python3 parity.py --inventory "$INVENTORY" \
  --packer ../delta/target/release/anton-chunk-study \
  --binary target/release/anton-metadata-mount \
  --output "$SCRATCH/parity.json"
```

For a matching ANTLAB03 archive add `--archive ARCHIVE --sidecar OUTPUT` to the capture command. Capture then verifies source content and writes a new sidecar. In a private mount namespace, start the variant with `anton-metadata-mount ARCHIVE EMPTY_MOUNT TELEMETRY_SOCKET SIDECAR --no-open`.

[Full-corpus capture](full-capture.json) · [Native parity](parity.json) · [Capture code](capture.py) · [Sidecar reader](src/metadata.rs)
