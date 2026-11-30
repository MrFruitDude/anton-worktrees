# Payload-first compression on Btrfs

Writing aligned payload ranges before pack framing cut cold worktree reads from **100 to 16 operations**. Cold Git object reads rose from **8 to 237 operations**, and retained space rose by roughly 0.6 MB. A 64 KiB grouped variant reduced Git read bytes relative to payload-first and caused more worktree read operations than buffered layout. [Payload-first pairs](results.json) · [Grouped pairs](grouped.json)

The fixture held the eight largest TypeScript blobs in the pinned public T3 source, one Git source and twelve linked worktrees. Each series used two reversed pairs on fresh networkless two-vCPU KVM guests with Btrfs `compress=zstd:3`. All eight guests installed byte-identical, standard aligned Git packs by pathname with strict indexing. The original buffered reference pack was generated on the disposable guest boot filesystem in every arm. The measured fixture volume received either the sequential bytes, payload then framing in separate synced passes, or the even and then odd 64 KiB blocks in separate synced passes. Each installed pack supplied shared ranges to the source and then the worktrees.

| Layout | Cold worktree ops / bytes | Cold Git ops / bytes | Retained whole volume | Lifecycle device writes |
| --- | ---: | ---: | ---: | ---: |
| Buffered | 100 / 3,526,656 B | 8 / 1,282,048 B | 2.21–2.28 MB | 21.23–21.45 MB |
| Payload-first | 16 / 1,564,672 B | 237 / 1,970,176 B | 2.87–2.90 MB | 22.09–22.12 MB |
| 64 KiB even/odd | 185 / 2,465,792 B | 116 / 1,470,464 B | 2.53 MB | 21.75–21.81 MB |

The measured read counts and byte totals were identical within each route. Warm reads issued zero device requests. The probes used `mincore` to establish that the pack and worktree pages were out of the guest page cache. Filesystem metadata and Git indexes stayed warm. Retained bytes use the Btrfs used-byte counters after sync and subtract the empty-volume baseline. Lifecycle device writes stop after sharing settles, before cold-read and edit controls. Timings are available in the raw output and reflect the host and guest cache states.

The payload-only pass created 118 extents with every framing gap sparse. Filling the gaps yielded 237 extents. The buffered pack had 58 extents and the even/odd pack had 115. The kernel accepted all 7,000,064 candidate logical bytes in every arm. Each staged layout matched all 22,217 FIEMAP page/target address lookups across the source and linked trees. Buffered FIEMAP matched 21,827 lookups and had 390 disagreements where compressed extent boundaries differed between pack and workfile mappings. The raw evidence retains example extent records. All file bytes, Git object reads, clean status, edit isolation and full fsck passed.

## Reproduce

Use the [same fixture and VM tooling](../README.md) and an ordinary buffered `aligned-pack` producer. Run from the `striped` directory. The wrapper invokes the existing cold file and Git probes automatically.

```sh
python3 run.py --bundle "$BUNDLE" --binary "$WRITER" --qemu "$QEMU" \
  --bios-dir "$BIOS" --kernel "$KERNEL" --parent "$SCRATCH" \
  --output "$SCRATCH/stripe-results.json"
```

Repeat with `--grouped` and a new output path for the even/odd control.
