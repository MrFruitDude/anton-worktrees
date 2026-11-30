# Compressed source packs through packaged T3 checkout

Official Linux T3 .5452 made twelve native Git worktree checkouts per profile. The two matched blocks reversed ordinary pack and aligned pack order. Both routes used system Git with T3's fast-checkout setting off and private T3, HOME and Git state. The runner rebuilt the eight-file fixture from the pinned public T3 bundle and checked its blob IDs, sizes and hashes against the isolated guest experiment. The files are the eight largest distinct tracked TypeScript blobs from that corpus. Their Git modes were preserved. The trial directory used native Btrfs `compress=zstd:3`. [Raw observations](results.json) · [Pinned guest fixture and device accounting](../results.json)

Stock used default `git pack-objects`. The aligned writer built a Git-readable pack from the same assets. Both paths installed their pack with native `index-pack --stdin --strict`, removed loose asset duplicates, ran fsck and verified native blob decoding. Both then used persistent authenticated `vcs.createWorktree` calls and immediately ran first native Git status. The aligned path completed two kernel sharing steps after all twelve creates. It shared eligible pack spans with the source and then shared the full source files with the twelve worktrees. Kernel acceptance and FIEMAP encoded/shared flags verify those operations.

The charged lifecycle includes fixture creation, pack generation, installation and validation, T3 startup and auth, twelve checkout/status windows, kernel sharing for the aligned arm and writeback. The actual timed profile wall also includes benchmark verification and server teardown. Linux task-accounted I/O covers the harness and its waited children. Writeback can include unrelated writes from the same mount. The compressed extent data verifies encoding and sharing in this host trial. The guest experiment supplies separately isolated whole-device allocation evidence.

Each arm also reopened four synthetic transcript threads through the actual Chromium UI, making four initial opens and twelve warm revisits with checked routes and rendered markers. Browser timing follows the checkout and sharing measurement. Each profile verified an isolated one-byte edit with exact mtime restored, preserved the source, the eleven sibling worktrees and the pack, then used native Git restore to recover the original mode-and-content manifest.

## Results

| Block | Arm | Cold create + status | Median warm create + status | All 12 creates + status | Post-checkout sharing | Charged lifecycle | Warm browser median |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Stock | 244 ms | 268 ms | 2.884 s | 0 | 10.669 s | 166.9 ms |
| 1 | Aligned + sharing | 316 ms | 162 ms | 2.133 s | 58 ms | 8.828 s | 125.8 ms |
| 2 | Aligned + sharing | 208 ms | 238 ms | 2.882 s | 473 ms | 8.777 s | 119.9 ms |
| 2 | Stock | 232 ms | 313 ms | 4.115 s | 0 | 11.257 s | 133.5 ms |

The aligned route finished sooner in both charged lifecycle pairs. Pack generation used 32 and 31 ms of CPU, compared with 371 and 354 ms for Git's ordinary builder. The aligned pack was 7,483,510 bytes before filesystem compression. The ordinary Git pack was 967,912 bytes. Each aligned profile recorded 118 accepted spans and 7,000,064 source bytes shared with the pack, then 84,193,980 logical bytes accepted across the twelve linked worktrees. All 48 checkouts and 64 browser opens passed validation. Two profile pairs on one host with one-minute load between 11 and 43 limit the latency and browser conclusions.

The aligned route did not reduce task-accounted writes before filesystem writeback. In paired order, they increased from 106.36 to 121.41 MB and from 106.76 to 119.53 MB. The native T3 profile phase also recorded more task backing reads in both aligned arms. Totals including filesystem-wide sync showed lower reads and writes, but they include unrelated mount activity. The aligned route's source and worktree sharing are verified with kernel acceptances and FIEMAP flags. The exact retained capacity comes from the separate isolated guest run, which used 18,165,760 bytes stock and 2,211,840 bytes aligned plus sharing. [Guest allocation evidence](../results.json)

## Reproduce

```sh
python3 -B bench/btrfs-ranges/aligned-git-pack/fs-compression/t3/run.py \
  --writer "$ALIGNED_PACK_WRITER" --t3 "$T3_BINARY" --bundle "$FIXTURE_BUNDLE" \
  --scratch "$PRIVATE_ZSTD_BTRFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py)
