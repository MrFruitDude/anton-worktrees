# Aligned delta-base packs through packaged T3

The same eight public TypeScript blobs, totaling 7,016,165 bytes, ran in two reversed pairs of fresh Btrfs `compress=zstd:3` profiles. Both arms used the official Linux T3 .5452 package, system Git, and native checkout with the fast-checkout setting off. A private executable wrapper selected `--delta-base` for the candidate. The benchmark reuses the parent checkout, first-status, kernel sharing, browser and restored-mtime edit checks. [Base harness](../README.md)

Native Git installed both packs with `index-pack --stdin --strict`. For each file, the delta-base arm proved that the original repository blob was a one-deep delta referencing an unreachable helper. Each helper contained the exact original bytes followed by its verified 64-byte marker. Git's reachable object listing retained all original blobs and excluded all helpers. The runner preserved Git's native fsck output and accepted only a dangling-blob message for a helper the pack inspection had already identified.

The native unpack probe measures eight `git cat-file blob` calls made during install verification. It checks their bytes against the original payload. The end-to-end T3 phase and per-request checkout plus first-status timings remain separate. Kernel sharing happens after the twelve creates and first statuses. Browser navigation happens after the operational window. Task-accounted I/O includes waited subprocesses. Neither encoded extent flags nor inode block counts establish exact compressed physical allocation on this shared host.

## Results

| Block | Pack | Cold create + status | Median warm create + status | All 12 creates + status | Charged lifecycle | Eight native blob reads |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Plain aligned | 144 ms | 153 ms | 1.824 s | 6.898 s | 28.9 ms |
| 1 | Delta-base aligned | 147 ms | 158 ms | 1.819 s | 6.220 s | 32.9 ms |
| 2 | Delta-base aligned | 147 ms | 208 ms | 2.647 s | 8.061 s | 32.2 ms |
| 2 | Plain aligned | 185 ms | 198 ms | 2.425 s | 8.252 s | 35.5 ms |

The delta-base writer took longer to build the pack in both pairs, 43→115 ms and 50→190 ms. Its checkout plus first-status totals were essentially unchanged in block 1 and 222 ms slower in block 2. The charged lifecycle finished sooner in both delta-base profiles, which reflects variation across startup, writeback and sharing as well as checkout. The native blob reads took 29.3→32.6 and 32.6→31.8 ms of CPU. The native T3 phase used 9.21→9.30 and 10.15→9.93 s CPU. Task-accounted backing reads in that phase rose from 16 KiB to 416 KiB and from 0 to 7.85 MiB. Two profile pairs on one shared host support a compatibility result, with limited evidence on the speed difference.

The delta-base pack was 7,483,621 bytes, 111 bytes larger than the plain aligned pack. Both recorded 7,487,488 inode-accounted bytes and Btrfs encoded/shared mappings. Every profile shared 7,000,064 bytes directly from its pack and accepted 84,193,980 logical source-to-worktree bytes. These host observations do not measure exact compressed extent allocation.

Git reported exactly eight expected `dangling blob` lines per delta-base profile and zero in the plain profiles. The runner captured the original stdout, preserved the strict pack verification, and verified every helper and target. All 48 checkouts, 64 browser opens and four same-size restored-mtime edit and peer-isolation checks passed. [Raw results](results.json)

## Reproduce

```sh
python3 -B bench/btrfs-ranges/aligned-git-pack/fs-compression/t3/delta/run.py \
  --plain "$PLAIN_WRITER" --delta "$DELTA_WRITER" --t3 "$T3_BINARY" \
  --bundle "$FIXTURE_BUNDLE" --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py)
