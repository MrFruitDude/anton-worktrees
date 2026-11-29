# Fork independent writable recovery views

`anton-checkpoint fork GENERATION NEW_GENERATION` creates a writable recovery view from a clean, detached source. The new receipt names its own checkpoint path and private writable layers. The source remains on disk. The archive and its optional base metadata remain shared immutable dependencies and must stay accessible. Seal a supported native edit with `close-next` before forking that result.

The test kept **latest plus two independently writable rollbacks** in **4,902,912 allocated ext4 bytes**. Original managed retention of the same views used 36,462,592 bytes. The two historical views preserved the state at each successful close. At the second close, the second rollback and latest initially had identical file state and separate writable layers.

| Ext4 allocation, 512-byte inode blocks | Bytes |
| --- | ---: |
| Stock native, latest only | 63,594,496 |
| Stock native, latest plus two full snapshots | 189,992,960 |
| Managed, original native rollback retention | 36,462,592 |
| Originals and verified forks before retirement | 36,605,952 |
| Managed, two forks and latest | 4,902,912 |
| Managed, after an independent rollback write | 20,692,992 |

The fork store used 1/12.97 as much space as stock latest alone and 1/38.75 as much as the same three stock views on ext4. Counts include the base, receipts and checksums, Git metadata, the native writable directory sets and three saved compiler page profiles. Shared inodes count once. Temporary inputs, processes and logs are outside the allocation comparison.

The fixture used a real 15,778,882-byte Cargo library in four Git worktrees. Two sessions changed different copies through ordinary OverlayFS file handles. The first fork hardlinked a 183-byte checkpoint whose source was explicitly read-only. The second used a verified copy of a 290-byte writable source checkpoint. Both replacements reopened before and after the test retired its own disposable original layers and predecessor checkpoint paths.

Every reopen checked all four file hashes and 12 directory attribute rows, including mode, nanosecond mtime and mapped ownership. Latest and the second rollback mounted concurrently, and a new write persisted only in the rollback after reopening. The other rollback and sibling worktrees retained their prior bytes and attributes. Eight Rust compiler invocations produced the same executable and printed `98` in each run.

The integrated writer passed with its paired mount and with the SHA-verified downloaded alpha.3 mount. The latter measured 4,898,816 allocated bytes for two forks plus latest, one ext4 block below the paired run due to base archive allocation. Eight refusal controls preserved the original data and destination state. They covered a cross-namespace active lease, native payload, unsupported root metadata, occupied or nested destinations, and corruption of the actual archive, metadata and checkpoint. The sidecar controls changed body bytes while preserving their checksum trailers. [Integrated run](integrated-linux.json) · [Downloaded alpha.3 reader](alpha3-reader-linux.json)

A separate clean fork from an alpha.3 receipt carried an idle proof for all four upper roots. `advance` through the private `STORE/current` pointer took its idle path, left the pointer unchanged and created no successor. [Idle proof check](idle-linux.json)

The lab retired only its own verified predecessors. `fork` leaves the source and store pointer in place. Publish any rollback selector and confirm its replacement before taking a separate retirement decision. Power-cut recovery was outside this run.

## Reproduce

Pass the archive writer and legacy checkpoint packer to seed the fixture. Test the new checkpoint writer and either the matching mount or a released reader. Linux requires FUSE, OverlayFS, unshare, Git and ext4 scratch.

```sh
python3 -B verify.py --writer "$ARCHIVE_WRITER" --packer "$BASELINE_CHECKPOINT" \
  --candidate "$FORK_CHECKPOINT" --mount "$MOUNT_READER" --study "$WORKING_SET_TOOL" \
  --rustc "$(rustup which rustc)" --inventory "$INVENTORY" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```

[Shared lab and original alpha.3 retention evidence](../README.md) · [Fork runner](verify.py) · [Idle checker](idle-check.py)
