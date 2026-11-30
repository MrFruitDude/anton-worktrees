# Direct Btrfs pack layout

`--clone-layout` snapshots one input at a time into an anonymous Btrfs reflink. The writer hashes that snapshot and clones its aligned spans into the temporary pack. It writes the remaining bytes normally and tries same-file reflinks for repeated framing pages using an eight-page cache. The writer publishes the pack only after validating all blob IDs. [Writer](../../src/clone_layout.rs)

The check used two pseudorandom assets, one with a 113-byte tail, in a disposable native Btrfs guest. Both source files started and remained contiguous. The pack and bound span map matched the original writer at commit `4cda655` byte for byte in plain and delta modes. Each mode cloned 8,388,608 payload bytes across 138 spans. FIEMAP verified 134 repeated framing-page references resolved to shared mappings. Results matched with input and output in the same directory and across a real Btrfs subvolume. [Reproducer](check.py) · [Raw results](results.json)

Native `index-pack --strict`, `verify-pack`, and `fsck --full` passed. Packing preserved the source inode, ownership, mode, size, mtime, ctime, and mapped ranges. Later source edits left both pack files unchanged. A stale blob ID produced no output or span map. The writer preserved an existing destination and refused explicit clone mode on an unsupported filesystem. The existing size and delta boundary tests also passed with clone mode.

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/aligned-git-pack/checks/clone-layout/check.py \
  --writer "$ALIGNED_PACK" --reference "$PRE_CHANGE_ALIGNED_PACK" \
  --qemu "$QEMU" --bios-dir "$BIOS_DIR" --kernel "$GUEST_KERNEL" \
  --parent "$SCRATCH" --output "$OUTPUT"
```
