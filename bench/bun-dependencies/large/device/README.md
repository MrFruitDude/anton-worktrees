# Physical space and device traffic for a large Bun dependency

![Retained Btrfs allocation and virtual device traffic in eight trials](comparison.png)

Four networkless QEMU/KVM guests ran in baseline, candidate, candidate, baseline order. Each used a fresh 768 MiB Btrfs fixture disk mounted with `compress-force=zstd:3` and `noatime`, with single data and DUP metadata profiles. Both arms opted in with `STRATA_BUN_OUTPUTS=1`.

Each fixture had two independently written 66,123,120-byte files at the same path in linked Git worktrees. FIEMAP verified that each file began with 33,554,432 encoded logical bytes, 32,568,688 ordinary logical bytes, and zero shared extents. The candidate shared the full file in four passes and 16 ioctl calls. Alpha.4 completed in one pass with zero submissions. The post-maintenance FIEMAP and content SHA-256 checks ran after remount.

| After maintenance and remount | Alpha.4 | Candidate |
| --- | ---: | ---: |
| Btrfs data disk-used bytes | 67,244,032 | 33,632,256 |
| Btrfs total disk-used bytes | 68,063,232–68,096,000 | 34,353,152 |
| Guest vdb read bytes / operations | 225,280 / 16 | 67,530,752 / 16,436 |
| Guest vdb write bytes / operations | 2,318,336 / 198 | 6,078,464–6,111,232 / 462–464 |
| Process CPU | 19.6–27.8 ms | 712.0–809.2 ms |
| Elapsed maintenance and remount | 0.132–0.308 s | 8.509–9.501 s |

The candidate saved 33,611,776 data bytes and 33,710,080–33,742,848 total bytes versus alpha.4. The difference in final metadata allocation was 98,304 bytes in the first pair and 131,072 in the reversed pair. The second alpha.4 guest also started with 32,768 more metadata bytes. A one-byte edit through the writable destination added 4,096 data disk-used bytes in both arms. The source data, modes, inode identities, ownership, link counts and intentional dirty Git state were verified independently. The edited destination bytes matched their expected digest after another remount.

Setup through the maintenance remount wrote 75,902,976–75,935,744 guest-device bytes for alpha.4 and 79,663,104–79,695,872 for the candidate. Each guest validated its counters with a 1 MiB write and post-remount read before the fixture was created. The maintenance phase begins after the fixture setup remount and metadata-only coverage checks. It includes every maintenance invocation, volume flush and settling remount. The numbers describe guest virtual-device traffic, allocator use and this cold synthetic workload. Host SSD traffic and actual device wear remain unmeasured.

## Warm cache left by installation

A separate reversed-order set repeated the exact fixture and enabled worker. The original writes were charged and flushed with `syncfs`. The only pre-maintenance checks were metadata reads. The page cache remained populated naturally and the guest did the same final remount and edit.

| Setup through maintenance and final remount | Cold candidate | Warm candidate | Warm alpha.4 |
| --- | ---: | ---: | ---: |
| Guest vdb read bytes / operations | 67,870,720 / 16,459 | 208,896 / 15 | 208,896 / 15 |
| Guest vdb write bytes | 79,663,104–79,695,872 | 79,695,872–80,056,320 | 75,935,744 |
| Guest vdb write operations | 1,550–1,552 | 1,552–1,574 | 1,288 |
| Process CPU | 1,540.6–1,589.5 ms | 718.1–835.6 ms | 597.9–714.2 ms |

Both warm candidate runs shared all 66,123,120 logical bytes. Their maintenance calls and volume flushes issued zero virtual-device reads. The 208,896 read bytes came during the final remount. The warm candidate preserved the cold candidate's allocator result of 33,632,256 data and 34,353,152 total disk-used bytes. Alpha.4 used 67,244,032 data and 68,096,000 total bytes in both warm guests. The independent edit added 4,096 data bytes in both arms. Retaining the original writes in cache avoided readback and reduced total process CPU in this fixture. The write traffic was slightly higher with the warm candidate.

[Warm raw results](warm-results.json) · [Exact cold runner and guest source](cold-source)

## Reproduce

Build the alpha.4 and experimental workers in release mode. The [runner](run.py) records each binary digest. Use `--strict-binaries` to require the two exact binaries used in this study. The base is `48314d4dc20a727db0cbdf6ecae1afc933afa96a`. SHA-256 of [the applied Git diff](https://github.com/MrFruitDude/anton-worktrees/compare/48314d4dc20a727db0cbdf6ecae1afc933afa96a...43c076f8bf1844b6910ace92d296c232da91c0a3) is `d8f8e762b8bb2b13e1088b94df83b98c4adf330d22a3cafb28b487251c3bba50`.

```sh
python3 run.py --bench "$STRATA_BENCH" \
  --baseline "$ALPHA4_BINARY" --candidate "$CANDIDATE_BINARY" \
  --kernel "$GUEST_KERNEL" --qemu "$QEMU" --bios-dir "$QEMU_BIOS" \
  --scratch "$SCRATCH_PARENT" --output "$NEW_RESULTS_JSON"
```

Select `--cache warm-install` with a separate output path for the warm trial. The runner creates a private scratch directory and removes it after all guests finish. Only synthetic fixture data is generated in the guest. [Raw results](results.json) contain file digests, kernel and tool provenance, allocation checkpoints, individual worker calls, and fixture-device reads and writes.
