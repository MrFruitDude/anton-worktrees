# Aligned Git pack on the public T3 corpus

The hybrid spent **729,088 B more** than ordinary worktree sharing on this corpus. It shared 1,175,552 bytes with the installed Git pack in every checkout, but recovered no additional Btrfs data bytes. This qualifies the exact corpus and uncompressed Btrfs layout. [Capacity observations](results.json)

## Blob inventory

The checksum-pinned source archive produced Git tree `b9fd7825cf27b09c946322d8f54d52884813154b` with 6,001 tracked paths and 114,354,961 bytes of path content. Git generated a normal full pack. For every unique tracked blob, the census paired Git's full object size with its `verify-pack -v` packed entry size. A delta contributes its packed delta entry bytes. Pack headers, trailers, trees, commits, and indexes are outside these blob-entry totals. [Inventory generator](inventory.py) · [Every blob and its paths](inventory.json)

| Population | Unique blobs | Content bytes | Native packed blob bytes |
| --- | ---: | ---: | ---: |
| All | 5,973 | 114,351,794 | 31,007,065 |
| At least 64 KiB | 230 | 61,244,932 | 17,624,500 |
| Eligible regular blobs | 1 | 1,177,576 | 1,172,209 |

Eligibility required at least 64 KiB and a packed size of at least 90% of full content. Only `SymbolsNerdFontMono-Regular.woff2` qualified. It represented 1.03% of unique blob content and 3.78% of native packed blob bytes.

## Full Btrfs fixture

Each arm used one fresh 4 GiB Btrfs device in a networkless KVM guest, with one source checkout and 12 ordinary Git linked checkouts. Each checkout contained all 6,001 tracked paths. The guest measured profile-aware Btrfs data, metadata, and system `disk_used` after `syncfs`. The table subtracts the matched empty volume measurement. The workload disabled compression, and the figures describe the guest filesystem. [Runner](corpus_capacity.py) · [Raw phase timings and counts](results.json)

| Layout | Whole volume before sharing | Retained data after sharing | Whole volume after sharing |
| --- | ---: | ---: | ---: |
| Ordinary Git pack and independent checkouts | 1,776,934,912 B | 1,616,240,640 B | 1,776,934,912 B |
| Ordinary pack and worktree sharing | 1,775,919,104 B | 162,127,872 B | 312,958,976 B |
| Hybrid aligned pack and worktree sharing | 1,776,484,352 B | 162,398,208 B | 313,688,064 B |

Both sharing layouts reflinked 4,416 regular paths from the source into each linked checkout. The other 1,585 paths were empty or inline and remain in the measured filesystem. The hybrid also shared the eligible blob's 20 aligned spans from its native pack into the source, then verified that all checkouts mapped those spans to the installed pack. Each sharing arm freed exactly 1,454,112,768 data bytes after the initial checkout. The hybrid pack files grew by 267,386 logical bytes and the device retained 270,336 additional data bytes. The 2,024-byte unshared font tail is one possible reason the original data allocation stayed referenced. This run did not isolate the tail's effect.

Every trial used native strict pack installation and passed `git fsck --full`. An edit in one linked checkout changed only its tracked font. Peer content, Git cleanliness, and pack and index checksums remained intact. The raw data separates checkout preparation, normal and aligned pack creation and install, and both sharing steps. One run per layout provides a capacity observation. Timing comparisons remain descriptive.

A separate decline control raised the size threshold above the largest blob. Selection returned no candidates, skipped the aligned producer, and created one ordinary native pack. It passed the same checkout and Git checks. Its native pack was 702 bytes larger than the other ordinary pack and occupied the same Btrfs data bytes.

## EOF tail follow-up

The 2,024-byte tail pinned the font's original data allocation. An isolated native control used the same font and asked `FIDEDUPERANGE` to share the donor's EOF tail at offset 4,096 with the font's tail at offset 1,175,552. The kernel accepted exactly 2,024 bytes. FIEMAP confirmed the shared tail, and bytes, inode, size, mode, and mtime matched. [Tail probe](tail.py) · [Kernel response](tail-control.json)

A separate full-corpus run repeated ordinary worktree sharing and compared it with the hybrid plus the same tail operation. Before the source was cloned to the 12 linked checkouts, its pack-backed body shared successfully and Btrfs data usage stayed at 1,616,510,976 B. After sharing the EOF tail, deleting the donor, and calling `syncfs`, data usage fell to 1,615,335,424 B and metadata stayed constant. This released 1,175,552 B from the original allocation before any worktree was reflinked. [Follow-up observations](tail-results.json)

| Follow-up layout | Retained data after sharing | Whole volume above empty after sharing |
| --- | ---: | ---: |
| Ordinary pack and worktree sharing | 162,127,872 B | 312,303,616 B |
| Hybrid with EOF tail sharing | 161,222,656 B | 312,872,960 B |

The tail operation let the hybrid save 905,216 data bytes in the matched comparison. It still used 569,344 B more whole-volume space because the metadata count was higher. Native Git validation and edit isolation passed. This is one matched capacity observation on the exact corpus.

```sh
python3 -B inventory.py --archive "$T3_SOURCE_TGZ" --scratch "$SCRATCH" --output inventory.json
TMPDIR="$SCRATCH" python3 -B corpus_capacity.py \
  --archive "$T3_SOURCE_TGZ" --inventory inventory.json --producer "$ALIGNED_PACK" \
  --qemu "$QEMU" --bios-dir "$BIOS_DIR" --kernel "$GUEST_KERNEL" \
  --parent "$SCRATCH" --output results.json --worktrees 12
```

To reproduce the follow-up, use a separate output path and add `--tail-followup` to the capacity command.
