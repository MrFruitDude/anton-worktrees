# Separately downloaded CLI with an installed Git shim

RC7 recovered all twelve cache hits in this installation. The twelve worktrees and their supporting files used **290.6 MB**, compared with **749.8 MB** for stock Git. Median checkout took **0.24 s** with RC7 and **1.04 s** with stock. Including the first status reversed the outcome. [Stock control](../../aligned-git-pack/fs-compression/snapshots/results.json) · [Apple Silicon release comparison](macos/README.md) · [Six published package checksums and native jobs](release-assets.json)

![Retained space, checkout time, and checkout plus first status for stock Git, RC6 and RC7](comparison.png)

The test replays the dispatch setup that missed RC6's sealed seed. The downloaded executable runs `register` with system Git on PATH, then runs `warm` after the installed Git shim takes the first PATH slot. Twelve `git worktree add` calls use the installed shim. The staged download and installed copy have different inodes. The fixture starts from the pinned 6,001-path public T3 bundle and retains the native original pack. [Runner](run.py)

The two RC6 rows are reused from the same alternate-CLI control. RC7 runs in a fresh networkless two-vCPU guest with a separate zstd Btrfs device and private user manager. Native Git verifies every tracked object ID and mode in the source, seed, and all 12 linked trees. The runner checks a private edit, peer isolation, unchanged pack hashes, and strict `fsck`. Backing reads and writes are guest block-device deltas. Retained space is Btrfs data, metadata, and system `disk_used` above the empty baseline after `syncfs`. [RC6 controls](../../aligned-git-pack/fs-compression/snapshots/alternate-warm-cli-control.json) · [Results](results.json)

The executable SHA-256 is a mandatory runner input. The raw data records the independently downloaded x86-64 glibc package identities. [RC6 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.6) · [RC7 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.7)

## Results

The installed RC7 shim used the seed for all 12 checkouts after the separate downloaded RC7 CLI warmed it. FIEMAP found sampled seed extents in each checkout. Both RC6 controls missed all 12 times with a valid sealed seed present. Each row includes the installed release, warmed seed, source, original native pack and index, and linked checkouts.

| Layout | Seed hits | Total retained above empty | Guest device reads | Guest device writes | Median create + first status |
| --- | ---: | ---: | ---: | ---: | ---: |
| RC6 alternate CLI, block 1 | 0/12 | 806,465,536 B | 0 B | 815,071,232 B | 1,374.5 ms |
| RC6 alternate CLI, block 2 | 0/12 | 807,768,064 B | 0 B | 817,094,656 B | 1,462.6 ms |
| RC7 alternate CLI | 12/12 | 290,615,296 B | 512,409,600 B | 305,545,216 B | 2,414.6 ms |

The test confirms dispatch and retention on this fixture. The successful RC7 path took more time through first status. The RC7 data comes from one fresh guest. RC6 also used about 290.6 MB when its installed command warmed the seed. The change in RC7 corrects the separately downloaded command. [RC6 installed command](../../aligned-git-pack/fs-compression/snapshots/README.md) · [Chart source](plot.py)

### How much can worktree sharing save here?

Stock Git used 86.50 MB before it created any linked worktrees. A tenfold reduction from the final 749.78 MB would allow just 74.98 MB for everything. If the original checkout and Git database keep their measured allocation, even twelve hypothetical zero-cost worktrees could reach only **8.67×**. Reaching 10× on this fixture requires saving space in the original repository too. RC7's actual 290.62 MB included 121.99 MB of file data and 168.62 MB of filesystem metadata above the empty baseline. [Source and twelve-worktree allocation samples](../../aligned-git-pack/fs-compression/snapshots/results.json) · [RC7 allocation breakdown](results.json)

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/worker-cost/installed-git/run.py \
  --bundle "$T3_SOURCE_BUNDLE" --inventory "$INVENTORY" --rc6-control "$RC6_CONTROL" \
  --rc7 "$RC7_RELEASE_BINARY" --rc7-sha256 "$RC7_BINARY_SHA256" \
  --qemu "$QEMU" --bios-dir "$BIOS_DIR" --kernel "$GUEST_KERNEL" \
  --parent "$SCRATCH" --output "$OUTPUT"
```
