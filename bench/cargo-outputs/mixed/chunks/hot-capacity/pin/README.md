# Pin selected checkpoint files

`anton-pin` builds a fresh Linux OverlayFS layers directory for a trusted, read-only checkpoint mount. It verifies each selected file against an explicit manifest for the intended tree and checkpoint version. It then creates ordinary upper files, sharing Btrfs extents for identical content where possible. The resulting upper and work directories can be used when starting new overlays.

## Usage

```sh
cargo build --locked --release
mkdir -m 700 /path/to/private
./target/release/anton-pin /path/to/checkpoint-lower verified.json /path/to/private/layers-new
```

Pass a read-only, checkpoint-aware FUSE root with `tree-NN/target` below it. Mount the archive and checkpoint with `--base-metadata FILE` so ordinary base files and their parent directories expose captured metadata and an empty xattr list. Keep the lower mounted from the same trusted immutable inputs until its new overlays are attached. For tree 00, use lower `tree-00/target`, upper `layers-new/upper-00` and work `layers-new/work-00`.

The manifest uses exact paths selected from an existing hot-file profile or chosen explicitly. Supply the final version’s size, SHA-256 and attributes from a trusted version record. A working-set residency profile can supply path names, but lacks the file identity fields needed here. The mode field is a decimal JSON integer. This is an entry from the live test.

```json
{
  "files": [
    {
      "path": "tree-00/target/debug/deps/libresized.rmeta",
      "size": 73738,
      "sha256": "f4f27daa644a106b14728c7b457e20823d25db1db8da7add9b37ef9b0d1482a6",
      "metadata": {
        "mode": 416,
        "uid": 0,
        "gid": 0,
        "mtime_seconds": 1700000000,
        "mtime_nanoseconds": 123456789
      }
    }
  ]
}
```

UID/GID are the IDs as seen in the namespace running the command. The prototype accepts single-link regular files with caller-owned ordinary permissions and owner read access. Ancestor directories must have the same mapped ownership and owner read, write and search access. Files and promoted ancestors require a verified empty xattr list. ACLs, arbitrary xattrs, special mode bits, atime, ctime, birthtime and inode identity are outside the supported metadata.

The command verifies the selected paths and their version-specific bytes and attributes. The caller supplies the trusted FUSE daemon, mount inputs and manifest. The command does not authenticate the entire archive generation or unselected paths. Run it with a caller-owned private output parent. A verified pin is published only with the rest of its entire generation via an exclusive directory rename. A later file mismatch leaves the requested destination absent. If the final parent sync fails, the error identifies the already-published destination. Files remain separate inodes. When the destination filesystem reports that cloning is unsupported, the tool writes an independent copy and verifies it.

## Live verification

Two 73,738-byte files in separate worktrees used the same content, one from a V5 peer edit and the other from the base. The test verified their different modes and nanosecond mtimes, shared Btrfs extents and five merged file paths. Independent writes through both OverlayFS paths left the sibling and immutable lower intact and survived reopen. An ext4 control used two separate ordinary copies. The stale-hash, stale-metadata, traversal, missing xattr support and existing-destination controls all refused publication. Competing publishers produced one winner. [Raw result](linux-result.json)

Run the synthetic fixture in new Linux user, mount and network namespaces. It uses the sibling demo’s two-hop packer requirement, the current checkpoint binaries, `filefrag`, and separate writable Btrfs and ext4 scratch roots.

```sh
python3 -B verify.py \
  --pin "$PIN_BINARY" --packer "$TWO_HOP_PACKER" --tool "$CHECKPOINT_PACKER" \
  --mount "$CHECKPOINT_MOUNT" --ext4-scratch "$EXT4_SCRATCH" \
  --btrfs-scratch "$BTRFS_SCRATCH" --output "$RESULT"
```
