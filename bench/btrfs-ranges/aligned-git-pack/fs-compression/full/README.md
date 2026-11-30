# Full public T3 source on compressed Btrfs

One complete three-arm run used the same public T3 commit, source checkout, four linked worktrees, Git and `compress=zstd:3` mount option. Each arm ran on a fresh networkless KVM guest with two virtual CPUs. The source has 6,001 tracked paths, 5,973 unique blobs and 114,354,961 tracked bytes. [Raw allocation, timing and correctness results](results.json)

| Route | Retained data | Retained metadata | Whole retained filesystem | Logical pack | Virtual device writes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stock Git | 245.92 MB | 61.64 MB | 307.56 MB | 30.97 MB | 345.22 MB |
| Ordinary Git pack, shared worktree files | 75.12 MB | 60.13 MB | 135.25 MB | 30.97 MB | 389.01 MB |
| Aligned blob pack plus ordinary remainder, shared worktree files | 68.63 MB | 62.49 MB | 131.12 MB | 78.97 MB | 434.60 MB |

Ordinary worktree sharing provided the largest reduction. The aligned layout saved another **4.13 MB (3.06%)**. Stock used **2.35× as much retained space** for this workload. It used 2.55× the logical pack bytes of stock and wrote 45.59 MB more to the virtual device than ordinary sharing.

The aligned route selected all 230 unique regular blobs of at least 64 KiB, regardless of compressibility. Git kept the rest of the object graph in a normal pack. The kernel accepted all 60,760,064 attempted logical bytes of aligned pack-to-source sharing. Both sharing routes reflinked 3,346 regular source paths into each linked worktree. The allocator accounted for inline and empty paths in the ordinary filesystem totals.

Each arm checked every tracked Git object ID and file mode in the source and all four worktrees. Git accepted all packs with `index-pack --strict` and passed `fsck --full --strict` after the original bundle pack was removed and again after editing and restoring a linked file. The edit appeared in native Git status and left source, peers and pack checksums intact.

Retained bytes are Btrfs profile-aware `disk_used` for data, metadata and system after `syncfs`, less the empty-volume sample. The guest used single data and DUP metadata. Device writes are settled guest block-sector deltas for the lifecycle, including temporary pack generation and native checkout writes, with verification edits afterward. No post-baseline reads reached the fixture device in this warm lifecycle. The measured checkout times varied during the single arm sequence. This run establishes retained allocation on the tested four-worktree workload.

The stock source and object catalog occupied 86.46 MB before creating any linked worktrees. Even if all four new worktrees added zero bytes, keeping that initial storage would cap the whole-volume improvement at **3.56×** for this fixture. A 10× result here would require shrinking the initial storage below 30.76 MB as well.

## Reproduce

Use the pinned [public fixture](../../../../discovery-mount/leaf-markers/mac-holdout/README.md), exact bundle SHA-256 `a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8`, and the [full corpus inventory](../../public-corpus/inventory.json). Build the [producer](../../src/main.rs) with `cargo build --locked --release`. Use a private scratch directory and a Linux kernel with built-in virtio and Btrfs support.

```sh
python3 run.py --bundle "$BUNDLE" --inventory "$INVENTORY" \
  --binary "$PRODUCER" --qemu "$QEMU" --bios-dir "$BIOS" --kernel "$KERNEL" \
  --parent "$SCRATCH" --output "$SCRATCH/full-zstd.json" --worktrees 4
```

The later direct writer retained 120.43 and 120.75 MB on this complete fixture. Both orders are compared with in-place-indexed controls. [Physical layout and read costs](../direction.md)
