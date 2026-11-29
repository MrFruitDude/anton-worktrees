# Automatic capture of detached Cargo copy-ups

## Results

Automatic capture and manual packing produced the same 217,596-byte checkpoint from 14 real detached copy-ups totaling 20,722,459 bytes. All eight measured sidecars and the frozen manual control had identical bytes.

| Wall time across four matched pairs | Median | Range |
| --- | ---: | ---: |
| Manual manifest preparation | 44.87 ms | 44.38–46.16 ms |
| Manual pack command | 301.50 ms | 296.73–321.47 ms |
| Manual preparation and pack | 346.37 ms | 341.11–367.63 ms |
| Automatic pack command | 301.07 ms | 297.71–307.91 ms |

The pack commands took similar time. Automatic capture avoided the explicit manifest preparation measured here. The frozen manual control took 303.26 ms for its pack command.

Both outputs reopened through native FUSE and OverlayFS with identical membership, bytes and supported attributes for all 28 files. The test verified 12 lower directories, nine merged target directories, three named Git branches, two clean statuses, and one preserved tracked edit. A new private write after reopening the automatic checkpoint survived another reopen. Its sibling and immutable lower file retained their prior digests.

The unsupported batch added one new file alongside the 14 valid edits. Creation changed the parent directory mtime, and automatic packing returned exit 3 at the directory guard. The requested sidecar stayed absent. The original checkpoint and all 15 native files, modes, mtimes, inode identities and xattrs were retained. Reopening the original layers recovered the mixed changes and the same Git statuses. [Raw measurements and binary digests](result.json)

## Method

The fixture uses three named native Git worktrees on Linux x86-64 ext4. Real Cargo files are assigned generic archive names. Four same-length replacements, four shrinking replacements, and four growing replacements use complete recorded variants. One mode-only and one mtime-only edit use the same bytes. Each edited path has a byte-identical original peer in another worktree. Two Git worktrees remain clean and the third carries a separate tracked-file edit.

The runner creates the archive and captures original metadata under the host owner. It mounts the archive inside a private user, mount, and network namespace. Each new native upper root inherits the mounted lower target's mode and mtime. All edits go through regular file handles and metadata calls on the merged paths. The packers receive the same detached native layers.

The manual command consumes the usual expected manifest. The runner also measures preparation from the detached file hashes and known paths. Callers that already have this manifest can use the command-only timing. Both timed arms use the same candidate binary, reverse order across four matched pairs, and write new output files. A separate control uses the frozen `f41e220` manual packer. The pack measurements exclude mount, edit, reopen, and verification time. The OS page cache is uncontrolled.

The reopened lower and merged views check all 28 files for exact length, SHA-256, permission bits, nanosecond mtime, and mapped ownership. The direct lower also checks its directory records. The merged view checks target directory attributes and Git branch, HEAD, and exact status. A post-reopen private edit probes sibling isolation. A mixed batch with an unsupported new file must publish no sidecar and leave the original detached layers available.

## Reproduce

Use a checkpoint packer with `pack-auto`, the matching source identity, the prior packer and mount, and the Rust archive writer with `create-indexed`. The recorded Cargo inventory and its artifact sources must be available. Set scratch to an ext4 directory with FUSE and OverlayFS available under unprivileged Linux namespaces.

```sh
python3 -B verify.py --writer "$ARCHIVE_WRITER" --baseline "$BASELINE_PACKER" \
  --mount "$CHECKPOINT_MOUNT" --candidate "$AUTO_PACKER" \
  --candidate-source "$SOURCE_IDENTITY" --inventory "$INVENTORY" \
  --scratch "$SCRATCH" --output result-new.json
```
