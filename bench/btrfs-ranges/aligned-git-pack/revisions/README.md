# Aligned Git pack for diverging binary revisions

An aligned reachable base and three Git deltas used **4,636,672 B** of median whole-volume Btrfs space. Ordinary Git packing with equally aggressive worktree sharing used **8,548,352 B**. The aligned layout saved **3,911,680 B (45.8%)** over that comparator. [Runner](revisions.py) · [Raw measurements](results.json)

## Workload

Two reversed runs used six fresh networkless KVM guests. Each pair started with a deterministic 4 MiB pseudorandom asset committed to `main`. Three sibling commits each replaced a different 4 KiB page with new pseudorandom bytes. Native Git created one linked worktree per branch.

- Stock used Git's ordinary pack with one full blob and three native deltas.
- Ordinary sharing kept the same pack. It constructed each revision in a new unpublished fixture file by reflinking the base and replacing the changed page. It verified the full file hash before publishing within the disposable checkout.
- Aligned sharing kept the original base commit and blob reachable. The experimental producer emitted the aligned base. A Python oracle appended three standard Git `REF_DELTA` objects containing the changed pages to the same pack. Git packed all remaining objects separately. Native strict pack installation and `verify-pack` found the same 12 objects in every arm, with each object stored exactly once.

The aligned arm shared the base checkout against the installed pack before making the same three reflink reconstructions. FIEMAP proved that all 4,194,304 bytes of the base mapped to the pack. Each sharing arm reused 12,570,624 matching bytes across the three linked checkouts. The three changed pages mapped to distinct private extents. Native `git fsck --full` emitted no dangling objects, and a post-measurement edit changed only its target worktree. Pack and index checksums stayed unchanged.

## Storage and setup I/O

The table reports medians of two observations per layout. Whole-volume usage includes Btrfs data, metadata, and system `disk_used` above each device's matched empty baseline after `syncfs`. It includes both packs and indexes in the aligned arm and excludes transient preparation peaks. Device I/O covers pack generation, installation, native linked checkouts, and sharing through each flush. The raw data records fixture preparation separately. A 1 MiB write and an uncached read validated the counters for every guest.

| Layout | Retained data | Whole volume above empty | Setup read bytes | Setup write bytes |
| --- | ---: | ---: | ---: | ---: |
| Stock Git | 20,987,904 B | 21,151,744 B | 0 | 22,646,784 |
| Ordinary pack + page sharing | 8,417,280 B | 8,548,352 B | 12,570,624 | 23,207,936 |
| Aligned base + deltas + page sharing | 4,505,600 B | 4,636,672 B | 12,570,624 | 24,723,456 |

The aligned arm added 281,938 serialized pack and index bytes and 1,515,520 device write bytes relative to ordinary sharing. The sharing phases include reading each staged file for the checksum before publication. The data covers this synthetic edit pattern and isolated virtual devices. It leaves real asset revision distributions and future repacks unmeasured.

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/aligned-git-pack/revisions/revisions.py \
  --producer "$ALIGNED_PACK" --qemu "$QEMU" --bios-dir "$BIOS_DIR" \
  --kernel "$GUEST_KERNEL" --parent "$SCRATCH" --output "$OUTPUT"
```
