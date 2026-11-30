# Shipping RC6 seed and direct Git pack on Btrfs

RC6 stores the seed in a read-only Btrfs subvolume. A seed hit creates a worktree in ordinary directories and reflinks files individually. The worktree roots stayed on the source checkout's device and had ordinary directory inodes. A temporary file could be hard-linked and renamed across linked checkouts. This preserves native worktree filesystem behavior and leaves their separate metadata charged. [RC6 checkout implementation](https://github.com/MrFruitDude/anton-worktrees/blob/v0.2.0-rc.6/src/seed/native.rs)

## Workload

Fresh networkless KVM guests mounted separate Btrfs volumes with `compress=zstd:3`. Each cloned the same public T3 bundle. Native Git created 12 linked checkouts of the 6,001-path source in every guest. The first sequence ran stock, RC6 with the bundle's ordinary pack, and RC6 with an aligned readback pack. A second sequence repeated the two RC6 arms in reverse order.

The guest ran the exact RC6 release installer with a private user manager and stopped its timer before timing checkouts. Registration and warming used the installed `anton-worktrees` CLI. The runner verified that the CLI and installed Git shim resolve to the same inode and match the published binary hash. The readback arm warmed the same sealed seed first, then used that read-only seed as the donor for all 230 unique regular blobs at least 64 KiB. Git packed the other reachable objects normally. The runner ran strict Git indexing on the newly built pack's existing inode, moved both new packs and indexes into the private repo, verified the same 6,374 reachable objects exactly once, and removed the original pack. [Runner](run.py) · [Corrected installed-CLI results](results.json)

Each checked-out path and the seed matched the Git object ID and mode. Strict `fsck` passed, and a tracked local edit left peers, the seed, and the pack hashes unchanged. The measured phases include the initial bundle clone, actual installer and seed warming where applicable, repacking where applicable, and native Git worktree creation plus first status. Capacity uses Btrfs `disk_used` for data, metadata, and system after `syncfs`, less the empty-volume baseline. Backing I/O spans the entire window between those samples and includes intervening verification. Full verification edits and checks happened after the final sample.

## Results

Both RC6 arms hit the sealed seed for all 12 checkouts in both sequences. FIEMAP found sampled seed extents in every linked checkout. Readback cloned 60,760,064 logical bytes from that same seed into the installed pack and verified native extent overlap. The table gives the one stock observation and medians of two RC6 observations per arm. The create plus first status column gives the median of the within-guest medians.

| Layout | Retained data | Retained metadata above empty | Total retained above empty | Guest device reads | Guest device writes | Create + first status | Charged phases through flush |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stock | 589,574,144 B | 160,202,752 B | 749,776,896 B | 0 B | 756,006,912 B | 1,292 ms | 18.57 s |
| RC6 with ordinary pack | 121,733,120 B | 168,853,504 B | 290,586,624 B | 512,409,600 B | 306,208,768 B | 2,682 ms | 36.88 s |
| RC6 with aligned readback pack | 106,334,208 B | 169,508,864 B | 275,843,072 B | 558,407,680 B | 325,851,136 B | 2,410 ms | 37.01 s |

The readback layout retained 14,743,552 B less than RC6 with the ordinary pack, about 5.1%. Metadata grew by 655,360 B. The readback route also incurred 45,998,080 B more device reads and 19,642,368 B more device writes. Both RC6 layouts used substantially less space than stock and took longer to create and check the worktrees in this workload.

## Dispatch control

The initial control warmed through the staged download while the separately installed Git shim was first on PATH. Those two copies had different inodes. The native dispatcher identifies its own shim by inode, so the staged CLI could select the installed shim as Git for warming. The installed shim then resolved system Git for checkout, which uses a different seed key. That control got zero hits with a valid sealed seed. The syscall audit saw the installed shim make its checkout queries, then execute ordinary native Git without reaching any FICLONE. Using the installed CLI for warming corrected the setup. [Alternate executable control](alternate-warm-cli-control.json) · [Fallback syscall audit](fallback-audit.json)

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/aligned-git-pack/fs-compression/snapshots/run.py \
  --bundle "$T3_SOURCE_BUNDLE" --inventory "$INVENTORY" \
  --rc6 "$RC6_RELEASE_BINARY" --binary "$ALIGNED_PACK" \
  --qemu "$QEMU" --bios-dir "$BIOS_DIR" --kernel "$GUEST_KERNEL" \
  --parent "$SCRATCH" --output "$OUTPUT"
```
