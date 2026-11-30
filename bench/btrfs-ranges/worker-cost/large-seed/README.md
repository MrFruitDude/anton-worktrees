# Large dense files in a private Btrfs seed

The prototype saved 32 MiB of retained payload allocation on four independent 32 MiB assets in both reversed blocks. RC6 used 256 MiB across the source, the sealed seed and one linked checkout. The prototype used 224 MiB. The linked checkout shared all of its payload with the seed on both routes. [Raw native trials](results.json)

The [private source patch](candidate.patch) gives files at or below 16 MiB first claim on RC6's original budget. It then considers already discovered large files in tree order. It reopens both files using the pinned path checks, checks density and uses the kernel's atomic comparison in sector-aligned slices up to 16 MiB. A rejected or partial slice ends that file's prefix. It retains RC6's 32 MiB attempted-byte, 128 candidate, 2,048 tree-row and 250 ms elapsed budgets. A kernel ioctl can outlast the soft deadline. Its maximum requested range is the same as RC6's.

| Fixture | Retained payload RC6 → prototype, blocks 1 / 2 | Warm wall RC6 → prototype, blocks 1 / 2 | Warm child CPU RC6 → prototype, blocks 1 / 2 |
| --- | --- | --- | --- |
| Four 32 MiB assets | 256 → 224 / 256 → 224 MiB | 852 → 649 / 639 → 652 ms | 650 → 491 / 549 → 502 ms |
| Two 16 MiB assets | 32 → 48 / 48 → 32 MiB | 1,300 → 494 / 1,215 → 1,239 ms | 169 → 169 / 269 → 195 ms |
| One 32 MiB asset followed by four 2 MiB files | 78 → 78 / 72 → 56 MiB | 818 → 1,643 / 435 → 465 ms | 160 → 188 / 181 → 198 ms |
| Dirty large file, sparse large file, matching large file | 188 → 172 / 188 → 172 MiB | 594 → 548 / 654 → 431 ms | 377 → 370 / 375 → 414 ms |

Both routes shared 2 MiB of the small files in the first mixed block and 8 MiB in the reverse. The prototype added 16 MiB of large-file sharing only in the reverse block. The dirty and sparse files shared no bytes in either block. The matching control shared 16 MiB on the prototype in both blocks. The legacy fixture saw one full-budget and one half-budget share on both routes.

These are 16 fresh native Btrfs trials with natural host caching. Warm starts at the registered `warm` command and includes Git creating its private tree. Checkout medians were within 12–14 ms on both routes. All seed and worktree contents matched the commit, native status was clean, and the source kept its intended contents. The largest mixed warm regression occurred in an arm that shared zero large-file bytes. Warm latency and full-budget hit rates need more controlled repetitions. Allocation is the union of mapped, unencoded Btrfs payload extents for the tested assets.

The four existing Btrfs donor unit tests passed on the prototype, covering matching bytes and inode metadata, a dirty donor, a sparse private destination and a symlinked parent.

## Reproduce

Apply the patch in a private checkout of RC6 source `a483149a6e696d76bbc95dd9cfcd1e3b5a7850b9` and build it with `cargo build --locked --release --bin strata-worktrees`. Download the official [RC6 x86-64 GNU archive](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.6). The runner checks its binary digest and uses a fresh disposable directory per route on a 4 KiB Btrfs mount.

```sh
python3 bench/btrfs-ranges/worker-cost/large-seed/run.py \
  --scratch "$SCRATCH" --release "$RC6_GNU" --prefix "$CANDIDATE" \
  --output "$SCRATCH/results.json"
READY_TEST_TMP="$SCRATCH" cargo test --release --locked seed::donor::linux::tests
```
