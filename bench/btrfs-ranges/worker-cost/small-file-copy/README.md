# Buffering small Btrfs checkout files

The experiment changes the Linux seed checkout to use explicit `read_exact` and `write_all` for nonempty tracked regular files up to 2,048 bytes. Larger files still use `FICLONE`. The threshold was set before measuring. The patch is research only. [Patch](experiment.patch)

Both executables were built from `v0.2.0-rc.7` (`38746761fb885b465e1df94e111166f3e50d8563`) with Rust 1.99.1 and separate Cargo target directories. Each guest installed its assigned executable and warmed a read-only seed through the installed CLI. Two opposite orders used a fresh private zstd Btrfs volume in each guest. Each guest created 12 linked worktrees of the complete 6,001-file T3 source tree and ran native `git status --porcelain=v1` immediately after each creation. Setup and seed warming precede these timings, with the natural page cache left in place. [Runner](run.py) · [Raw measurements](results.json)

Per-checkout wall times are medians of 12 samples. The create-plus-status timing includes a trace read and worktree bookkeeping. Device counters cover checkout and status through `syncfs`, including filesystem metadata. Retained bytes use Btrfs `disk_used` above the empty volume, including the source, original Git pack, installed state, sealed seed, and all linked worktrees. Device bytes are virtual block I/O. Final integrity checks follow the measured window.

## Results

Buffered copy did not materially reduce reads and cost more storage in both pairs. Each checkout had 1,585 eligible files totaling 1,671,933 content bytes. FIEMAP reported all 1,585 inline in the sealed seed and first linked worktree of every run.

| Pair | Arm | Create median | Create + status median | Device read bytes | Device write bytes | Retained bytes |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Ordinary | 235 ms | 2,786 ms | 512,409,600 | 158,334,976 | 290,680,832 |
| 1 | Small copy | 241 ms | 2,513 ms | 512,409,600 | 163,766,272 | 297,521,152 |
| 2 | Small copy | 287 ms | 2,853 ms | 512,409,600 | 167,968,768 | 297,095,168 |
| 2 | Ordinary | 235 ms | 2,388 ms | 512,458,752 | 158,531,584 | 290,750,464 |

Small copy raised writes by 5.43 MB and 9.44 MB and retained allocation by 6.84 MB and 6.34 MB, almost entirely metadata. The median create-only time rose in both pairs. Create plus status moved in opposite directions, so two pairs leave the elapsed effect uncertain.

All four guests recorded 12 seed hits, matched every tracked Git blob and executable bit, and retained the original pack and index. Native strict `git fsck`, independent editing and restoration of a shared large asset, and cross-worktree hardlink and rename checks passed. The raw phase named `install_and_register_rc6` comes from the reused guest helper and records RC7 installation in this run.

## Reproduce

Extract the tag with `git archive` twice. Apply `experiment.patch` to one extraction with `git apply`. Build both with `cargo build --locked --release` and separate `CARGO_TARGET_DIR` values.

From the repository root, provide the same [source bundle and inventory](../../aligned-git-pack/public-corpus/README.md), a Linux KVM guest kernel with virtio and Btrfs support, and a scratch directory for device images.

```sh
python3 -B bench/btrfs-ranges/worker-cost/small-file-copy/run.py \
  --bundle /path/to/source.bundle \
  --inventory bench/btrfs-ranges/aligned-git-pack/public-corpus/inventory.json \
  --ordinary /path/to/ordinary/strata-worktrees \
  --small-copy /path/to/patched/strata-worktrees \
  --tag-commit "$(git rev-parse 'v0.2.0-rc.7^{commit}')" \
  --rustc "$(rustc --version)" \
  --qemu /path/to/qemu-system-x86_64 --bios-dir /path/to/firmware \
  --kernel /path/to/vmlinuz --parent /path/to/scratch --output /path/to/results.json
```
