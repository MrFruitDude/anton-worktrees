# Verify direct pack readback

On Linux Btrfs, `--pack-readback` clones aligned ranges from each opened workfile into the private pack. It then reads that object's staged bytes forward in buffers of up to 1 MiB. The staged bytes drive the Git blob or delta base hash, Adler-32, and pack trailer. Only the short edge of an object needs a workfile read. The writer validates the requested object ID before publishing the pack and span map. Git can subsequently read the same pack inode. [Writer](../../src/main.rs) · [Btrfs implementation](../../src/clone_layout.rs)

The native check compared complete plain and delta packs and their bound span maps with the original writer. FIEMAP verified 8,388,608 cloned bytes across 138 ranges and 134 shared framing-page references in each pack. Strict Git pack installation, object verification, and source-edit isolation passed. A concurrent edit to a pending page of a 32 MiB source caused an object-ID mismatch and left no pack or span map. The check also verified no-clobber, cross-device clone refusal, and refusal on a non-Btrfs destination. Ordinary buffered mode successfully packed and verified the foreign-device input. [Reproducer](check.py) · [Raw results](results.json)

This check covers mappings and integrity. The separate isolated device experiments measure the I/O effect.

```sh
python3 -B bench/btrfs-ranges/aligned-git-pack/checks/pack-readback/check.py \
  --writer "$ALIGNED_PACK" --reference "$PRE_CHANGE_ALIGNED_PACK" \
  --scratch "$BTRFS_SCRATCH" --unsupported-scratch "$NON_BTRFS_SCRATCH" \
  --output "$OUTPUT"
```
