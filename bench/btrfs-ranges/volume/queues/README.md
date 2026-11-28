# Storage and I/O for the Linux worktree index

Each fresh Btrfs guest contained one public T3 checkout and twelve sparse linked worktrees. Each worker saw the same 78,259 tracked files. The baseline stores each worktree path in its SQLite index. The compact version uses shorter Git worktree identifiers, the interned version also stores each distinct relative file path once, and the window version changes how the baseline reads candidates from SQLite. The preview uses the interned layout for new queues and supports the two earlier layouts. These isolated binaries measure the effect of the individual changes.

Storing each distinct relative path once cut the queue from **27.77 to 15.54 MB** and the retained volume from **578.13 to 557.71 MB** on average. Maintenance wrote **23.5% fewer bytes in 29.4% fewer operations**. Read bytes fell 0.2%. The CPU and elapsed-time results changed direction between the two blocks. The standalone window scan saved 22 worker passes in each block and had higher CPU and elapsed time than the baseline in both.

| Variant | Passes | SQLite MB | Retained MB | Read MB | Written MB | Guest CPU s | Elapsed s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 75 / 75 | 27.77 / 27.77 | 577.22 / 579.04 | 1742.2 / 1746.9 | 396.2 / 367.9 | 130.1 / 35.7 | 351.3 / 114.5 |
| compact | 75 / 75 | 27.73 / 27.73 | 578.83 / 579.39 | 1749.3 / 1750.0 | 396.7 / 371.7 | 122.5 / 34.5 | 331.4 / 105.5 |
| interned | 75 / 75 | 15.54 / 15.54 | 557.97 / 557.45 | 1741.0 / 1740.4 | 297.5 / 287.1 | 68.2 / 50.8 | 198.5 / 153.3 |
| window | 53 / 53 | 27.77 / 27.77 | 577.77 / 579.09 | 1749.4 / 1749.8 | 393.2 / 381.2 | 133.8 / 116.3 | 443.3 / 363.0 |

Each cell lists the first block followed by the reverse-order block. Sizes use decimal MB and include the shared Git catalog, all checkouts, SQLite state and Btrfs data, metadata and system allocation above empty. Reads and writes are bytes on the guest's dedicated worktree device during the entire maintenance phase, including the final flush. The guest cleared its page cache before maintenance. Counts include worktree content comparisons and database I/O. Each device had a positive read control. Checks covered the SQLite index, tracked manifests before and after, clean Git status, and an independent edit. All runs used plain Btrfs. The [filesystem compression comparison](../README.md) used a separate set of devices.

The virtual machines ran on a busy shared host. The first completed baseline used a memory-backed host directory for its virtual disk. The remaining trials used an ext4-backed host directory, including the entire reverse block. The guest-visible filesystem and counter methods stayed the same. Host scheduling and backing storage affected elapsed time. The final baseline was restarted on a fresh device after an interrupted guest. Only completed trials are included. Two trials per configuration provide limited evidence about CPU or latency.

The short guest path, `/fixture`, minimizes the gain from compact worktree identifiers alone. In a separate host test with long roots, the v2 database occupied 52.09 MB and v3 occupied 27.73 MB. After the worker finished, the baseline, compact and window host trials each retained 144,338,944 bytes of unique tracked data. The separate range-probing tool ran afterward and is excluded from that figure. [Host v3 measurements](compact-full.json.gz) · [Host v2 window measurements](window-full.json.gz) · [Baseline host workload](../../buffered/README.md)

A separate test repacked a disposable copy of the shared public catalog with native Git. Nine packs became one, reducing catalog file lengths from 157.85 to 150.92 MB. Git saw the same 407,105 objects and refs, and a connectivity check passed. Repacking used 12.1 CPU seconds. This measured catalog file lengths, while the table measures remounted filesystem allocation. [Catalog measurements](catalog-repack.json) · [Offline runner](catalog_repack.py)

## Reproduction

Use the same public [source revisions](../../../results/t3-source-corpus.md). Build each worker with `cargo build --release --locked` from its source revision. The raw JSON records SHA-256 digests for the four actual worker executables and the guest kernel. The host runner writes a checkpoint after each verified volume. Running from the repository root, supply the four worker paths and the offline guest dependencies.

```sh
python3 bench/btrfs-ranges/volume/volume.py \
  --binary "$BASELINE" --compare "compact=$COMPACT" --compare "interned=$INTERNED" \
  --compare "window=$WINDOW" --pairs 2 --volume plain --catalog "$BARE_CATALOG" \
  --qemu "$QEMU" --kernel "$KERNEL" --bios-dir "$QEMU_BIOS" --output "$OUTPUT"
```

| Worker build | Source revision |
| --- | --- |
| Baseline | [73c0cb8](https://github.com/MrFruitDude/anton-worktrees/commit/73c0cb8e69aa732d415f64b031f5c37fa998b6af) |
| Compact | [66c6972](https://github.com/MrFruitDude/anton-worktrees/commit/66c6972c4580161ff27c54f8ba7d7ff2d5f15ee0) |
| Interned | [d407bfe](https://github.com/MrFruitDude/anton-worktrees/commit/d407bfe3aa67ec87f7798cd277d22bd767c8d259) |
| Window | [5f4eb1d](https://github.com/MrFruitDude/anton-worktrees/commit/5f4eb1d6e67a810c447ace040f5a51eeee0cf432) |

[Device observations](device.json) · [Verify the schedule, manifests and metrics](summarize.py) · [Guest measurements](../guest_volume.py) · [Host runner](../volume.py)
