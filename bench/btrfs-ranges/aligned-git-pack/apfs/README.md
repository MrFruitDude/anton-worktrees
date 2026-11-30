# One-blob Git packs from whole-file APFS clones

Native Git 2.52.0 on an Apple Silicon Mac mini accepted offset-preserving packs for four real T3 TypeScript blobs. The packs retained 864 of the 1,089 logically unchanged 4 KiB pages at their source addresses. Whole-volume allocation still grew **655,360 bytes (11.6%)** against stock Git. [TypeScript trial](results.json)

Each arm used a new private APFS volume with a source and four linked worktrees. Both arms used whole-file APFS clones for the linked files. The stock arm used Git's ordinary repack. The candidate used one reachable blob per pack and a separate native pack for commit and tree objects.

| Real asset trial | Stock retained volume | Same-offset retained volume | Stock logical packs | Same-offset logical packs |
| --- | ---: | ---: | ---: | ---: |
| Four TypeScript blobs | 5,656,576 B | 6,311,936 B | 616,025 B | 4,773,264 B |
| Ghostty WASM | 1,114,112 B | 1,089,536 B | 198,527 B | 661,168 B |

Every candidate pack started as a whole-file clone of the source. The writer read that private clone and checked the native blob OID. It encoded the first 4 KiB of each 64 KiB stripe using raw DEFLATE, padded the header with empty blocks, and left the remaining bytes at their original offsets. It wrote changed header pages and the final stream/hash trailer. Native `git index-pack --strict PATH.pack` built the index in place. Both files moved into Git's object store by rename. Full strict fsck, exact object access, clean linked status and isolated edits passed.

The independent-file and clone controls verified the physical mapping probe. The 4 KiB control write split four pages. TypeScript lost 225 of its logically unchanged pages, of which 222 were the three pages immediately after written stripe headers. That pattern is consistent with 16 KiB CoW on this host. The random binary control failed compression fit before any pack writes.

## Binary control

The eligibility screen examined the 230 unique regular blobs of at least 64 KiB and identified seven binaries by known file extension or a NUL in the first 8 KiB. Five real GLB models and one WOFF2 font failed the exact prefix-fit check. The single eligible blob was Ghostty WASM. Its estimated private pack cost was 172,032 bytes using the observed 16 KiB touched windows, plus 4 KiB for its added index. A fresh native singleton stock pack on the screening host measured 200,121 bytes. [Binary inventory and fit](binary-screen.json)

The native WASM pairs saved 24,576 whole-volume bytes in both orders while retaining 120 of 150 unchanged full pages at their source addresses. Its logical pack grew by 462,641 bytes. [First order](binary.json) · [Reverse order](binary-reverse.json)

Whole-volume figures are APFS used bytes after a flush and remount, minus an empty baseline on the same image. Logical pack sizes report archive size. These were local fixture runs with no transport or cold-clone timing.

Allowing larger compressed prefixes on each stripe admitted zero additional blobs across all 230 considered. [Adaptive fit screen](adaptive/README.md)

## Reproduce

Use the pinned public source bundle, SHA-256 `a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8`. Prepare the subset and transfer only the selected files and asset manifest to Apple Silicon macOS. The [private image helper](../../../apfs-compression/pack/inline/benchmark.py) uses a disposable APFS image.

```sh
python3 run.py prepare --bundle "$BUNDLE" --output "$TEXT_ASSETS"
python3 binary_screen.py --bundle "$BUNDLE" --assets "$BINARY_ASSETS" \
  --output "$SCREEN"
python3 run.py verify --image-helper "$IMAGE_HELPER" --assets "$TEXT_ASSETS" \
  --scratch "$SCRATCH" --output "$SCRATCH/apfs-text.json"
python3 run.py verify --image-helper "$IMAGE_HELPER" --assets "$BINARY_ASSETS" \
  --scratch "$SCRATCH" --output "$SCRATCH/apfs-binary.json"
```
