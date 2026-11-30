# Filesystem-compressed Git packs

The eight largest distinct TypeScript files in the pinned public T3 fixture contain 7,016,165 bytes. A normal Git asset pack occupied 967,912 logical bytes. The page-aligned pack occupied 7,483,510 logical bytes. Btrfs zstd compressed the latter on disk and shared 7,000,064 logical bytes of it with the checked-out source files. The original checkout and all twelve linked worktrees passed Git status, content, and edit-isolation checks.

| Whole Btrfs volume above empty | Stock Git | Shared worktrees | Shared pack and worktrees |
| --- | ---: | ---: | ---: |
| First series, median of two orders | 18,165,760 B | 2,781,184 B | 2,211,840 B |
| Fresh second series, median of two orders | 18,182,144 B | 2,797,568 B | 2,211,840 B |

Temporary virtual-device writes increased. In the first series the aligned route wrote 22.64 and 22.67 MB, compared with 20.53 and 20.56 MB when only worktrees shared. All arms recorded zero post-baseline guest-device reads during the warm lifecycle. The second series timed pack generation, strict native indexing, checkout, and sharing separately. Native checkout wall times varied with order. Both aligned runs used less CPU to generate the pack and more CPU for native indexing than the shared-worktree control. [Whole-device series](results.json) · [Phase-level repeats](phases.json) · [Packaged T3 profiles and browser timings](t3/README.md)

## Full and incremental Git transfers

The harness created two identical commits on each route and performed standard protocol-v2 clone and fetch operations over a file transport with local cloning disabled. Git recorded the actual received pack streams. Each receiver passed full fsck and reconstructed the expected commit and bytes.

| Source repository layout | Initial clone pack | Incremental fetch pack |
| --- | ---: | ---: |
| Ordinary Git pack | 968,896 B | 635 B |
| Plain aligned pack | 7,484,494 B | 635 B |
| Aligned pack with private delta bases | 968,896 B | 635 B |

The delta-base clone pack matched the stock SHA-256 checksum. All three incremental streams were byte-identical. The delta route took 441 ms to clone in this single observation, compared with 84 ms for stock and 145 ms for plain aligned. Setup order and local transport limit latency conclusions. The differently encoded on-disk packs remained eligible for native Git maintenance. [Transport runner](transport.py) · [Captured stream lengths and digests](transport.json)

A separate six-guest trial compared ordinary worktree sharing, the plain aligned pack, and the delta-base layout. Both aligned layouts retained **2,211,840 bytes** above the empty volume in both orders. Each accepted 7,000,064 logical bytes from the pack. The delta format cost another 111 logical pack bytes. On packaged T3, it produced mixed checkout timings, and all eight private bases appeared as dangling blobs in default fsck output. Normal Git repacks invalidated the original sharing map. [Device records](delta.json) · [Paired T3 lifecycle](t3/delta/README.md) · [Mac GC and repack behavior](../portability/delta/README.md)

The selected eight files account for about 6% of all tracked bytes in this T3 fixture. A separate full-corpus run covers all 6,001 paths. [Full source and device accounting](full/README.md)

## Reproduce

`run.py` runs on Linux with KVM, a readable guest kernel, QEMU, and the pinned source bundle. Each arm uses a fresh Btrfs device mounted with zstd level 3. Allocation is the sum of the filesystem's profile-aware data, metadata and system bytes above its own empty-volume baseline after sync. The phase timer includes CPU for the guest process and reaped children. Run with a new output filename each time.

```sh
python3 run.py --bundle "$T3_BUNDLE" --binary "$ALIGNED_PACK" \
  --qemu "$QEMU" --kernel "$GUEST_KERNEL" --bios-dir "$BIOS_DIR" \
  --parent "$SCRATCH" --output "$RESULTS"
python3 transport.py "$ALIGNED_PACK" "$T3_BUNDLE" results.json
```

Add `--delta-compare` for the private-base comparison.
