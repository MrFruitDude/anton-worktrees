# Aligned Git pack capacity on Btrfs

Two reversed runs compared three layouts in six fresh, networkless KVM guests, each with its own Btrfs device. Each fixture contained two deterministic 4 MiB pseudorandom blobs, a text file, a symlink, one source checkout, and 12 native Git linked checkouts. Git installed an asset-only pack with `index-pack --stdin --strict` before the harness removed the two duplicate loose blobs within the fixture. Other Git objects stayed loose. [Runner](capacity.py) · [Raw results](results.json)

The ordinary arm kept independently written worktree files. The second arm used the native Btrfs deduplication ioctl to share each asset from the source checkout to its 12 linked checkouts. The aligned arm first shared all producer-advertised spans from the installed pack into the source checkout, then shared the whole source assets to the linked checkouts. The harness checked that each aligned span matched the pack's actual FIEMAP addresses in all 13 checkouts. Both aligned runs shared all 8,388,608 asset bytes with the installed pack across 138 spans.

| Layout | Retained data before sharing | Retained data after sharing | Whole-volume used above empty after sharing |
| --- | ---: | ---: | ---: |
| Ordinary Git pack | 117,444,608 B | 117,444,608 B | 118,001,664 B |
| Ordinary pack + worktree sharing | 117,444,608 B | 16,781,312 B | 17,108,992 B |
| Aligned pack + pack-backed sharing | 118,009,856 B | 8,957,952 B | 9,793,536 B |

The aligned layout saved **7,823,360 B of retained data** and **7,315,456 B of whole-volume used space** relative to ordinary worktree sharing, about 47% and 43% respectively. The aligned pack occupied 565,248 B more data than the ordinary pack. After sharing, the FIEMAP union matched the Btrfs whole-device data count in every trial. Whole-volume used space includes Btrfs data, metadata, and system `disk_used` above the fresh empty baseline after `syncfs`. The table reports medians. Files stored inline, including the 1,128-byte pack indexes, contributed to Btrfs metadata. The measurement covers the fresh virtual filesystem and excludes transient peak usage during preparation. The filesystem was sampled after a flush with the fixture still mounted.

| Stage | Ordinary Git pack | Ordinary + worktree sharing | Aligned + pack-backed sharing |
| --- | ---: | ---: | ---: |
| Pack generation | 448.7 ms | 399.3 ms | 108.3 ms |
| Native pack install and verification | 341.6 ms | 347.7 ms | 279.4 ms |
| Twelve native checkouts | 392.9 ms | 395.7 ms | 552.2 ms |
| Pack to source sharing | n/a | n/a | 10.2 ms |
| Source to linked checkout sharing | n/a | 37.9 ms | 25.3 ms |

Timings are descriptive for the two trials per arm. The runner recorded repository preparation and final flush separately. Before and after editing one linked checkout, native Git passed `fsck --full`. A one-byte edit within an aligned span dirtied only its target checkout. The pack and its index remained byte-identical and every peer retained its expected content. The test used new repos and measured capacity before the edit. It leaves repacking and object-store lifecycle behavior unmeasured.

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/aligned-git-pack/capacity.py \
  --producer "$ALIGNED_PACK" --qemu "$QEMU" --bios-dir "$BIOS_DIR" \
  --kernel "$GUEST_KERNEL" --boot-parent "$SCRATCH" --output "$OUTPUT"
```
