# Cold rescan of already-shared Bun files

![Cold repeat scan virtual disk reads, CPU and writes](comparison.png)

Each of four networkless QEMU/KVM guests started with a fresh compressed Btrfs fixture disk. Baseline and skip workers ran in reversed pairs. Both completed the first sweep and shared the same two 66,123,120-byte files. The pair combines 33,554,432 encoded bytes and 32,568,688 ordinary bytes. The test uses the deterministic mixed payload from the parent study.

After the first sweep, the harness advanced only the private `bun_cursor.next_scan` schedule. It verified the SQLite memo rows byte-for-byte across that update, then flushed, unmounted, and remounted Btrfs before running the worker again. The guest kernel boot stayed the same and each maintenance call ran in a new process. After the second sweep, the harness checked that the real memo keys and values were preserved through worker-managed renewal. FIEMAP, full SHA-256, inode metadata, and dirty Git status were also checked.

## Second sweep

The candidate skipped all 66,123,120 logical bytes in both runs and issued zero dedupe ioctls. FIEMAP proved 32,568,688 ordinary bytes were already shared. Eight verified range memos covered 33,554,432 encoded bytes. The baseline received 66,123,120 accepted bytes from 16 ioctls over extents already shared by the first sweep. Both workers still took four budgeted passes.

| Maintenance through final remount | 43c076f baseline | Shared-range skip |
| --- | ---: | ---: |
| Guest vdb read bytes / operations | 67,629,056 / 16,445 | 376,832 / 32 |
| Guest vdb write bytes / operations | 3,211,264 / 242 | 3,080,192 / 242 |
| Process CPU | 210.5–276.4 ms | 27.1–27.8 ms |
| Elapsed | 2.963–4.722 s | 0.124–0.133 s |
| Btrfs data disk-used bytes | 33,632,256 | 33,640,448 |
| Btrfs total disk-used bytes | 34,385,920 | 34,394,112 |

Neither worker's allocator totals changed during the second sweep. The 8,192-byte difference between arms was already present after the first sweep. The measurement does not isolate SQLite allocation from other volume data. The manual schedule update and its pre-scan remount were measured separately. The counters cover guest-device traffic, including metadata and ordinary process work. Host device traffic, a reboot, and general production workloads remain unmeasured.

## Reproduce

The baseline is exact commit `43c076f8bf1844b6910ace92d296c232da91c0a3`. The follow-up patch SHA-256 is `22d503282bdeb866d479d71e01b5f749321a7020026902a92bd943829deba945`. Build the [baseline](https://github.com/MrFruitDude/anton-worktrees/tree/43c076f8bf1844b6910ace92d296c232da91c0a3) and [candidate](https://github.com/MrFruitDude/anton-worktrees/tree/0cf9d604ae6c8c76912ee19535a933694e8559e6) using `cargo build --locked --release`. Set `STRATA_BENCH` to the absolute path of this repository’s `bench` directory. Both commits need to be available locally. The public runner verifies the production source diff, records both local binary hashes, and accepts `--strict-binaries` to require the original binaries.

```sh
python3 run.py --bench "$STRATA_BENCH" --baseline "$BASELINE" --skip "$SKIP" \
  --kernel "$GUEST_KERNEL" --qemu "$QEMU" \
  --bios-dir "$QEMU_BIOS" --scratch "$SCRATCH_PARENT" --output "$NEW_RESULTS_JSON"
```

[Runner](run.py) · [Guest](guest.py) · [Raw results](results.json)

The first harness attempt is excluded from these results. It expected byte-identical memo rows after the worker intentionally renewed them. The final harness verifies exact rows across the manual schedule update and stable memo keys and values across renewal.
