# Ghostty WASM through T3's native APFS checkout cache

The public Ghostty WASM blob from the pinned T3 source cohort ran on a Mac mini (Macmini9,1, macOS 27.0.1, native Git 2.52.0) through the official T3 .5452 server. Two fresh profile pairs reversed stock packaging and Rust same-offset packaging. Each fixture used the same blob, source checkout, commit and four branches. Native Git indexed both single-blob packs in place. A rename kept the pack inode, and Git pruned the duplicate loose blob. Commit and tree objects stayed loose in both arms. [Raw measurements](results.json)

Each profile enabled T3's built-in fast worktree checkout and verified the setting by readback. One cold request populated the built-in cache. Three warm `vcs.createWorktree` requests used a persistent authenticated connection, followed immediately by native Git status. All four cold requests missed the cache. All twelve warm requests matched the cached WASM's APFS clone ID. All sixteen checkouts had the requested branch, commit, index, mode, blob bytes and clean first status.

Each isolated APFS image charged the source, pack and index, all four worktrees, the T3 cache and retained profile metadata once. The image capacity was settled by detach/reattach after T3 stopped and before the edit probes. Private HOME, XDG directories and server logs were outside that image. Image occupancy includes filesystem metadata and can vary between profiles. These are application-level measurements, separate from the [pure APFS pairing](../../apfs/README.md).

## Results

| Pair | Arm | Cold create + first status | Median warm create + first status | Fixture, pack, cache readiness and 4 checkout/status windows | Retained volume |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Ordinary | 157.7 ms | 150.6 ms | 827.5 ms | 4,808,704 B |
| 1 | Same-offset | 169.8 ms | 145.0 ms | 905.4 ms | 4,804,608 B |
| 2 | Same-offset | 170.5 ms | 146.5 ms | 820.1 ms | 4,763,648 B |
| 2 | Ordinary | 185.9 ms | 158.1 ms | 914.4 ms | 4,829,184 B |

The Rust pack was 660,921 logical bytes versus 198,312 for ordinary Git. Physical mapping on both images confirmed that 120 of the 150 advertised source-in-place pages shared their original addresses. Total retained capacity was 4 KiB lower in pair 1 and 64 KiB lower in pair 2. The measured setup and checkout total disagreed by pair. That total includes source fixture creation, native pack generation and verification, first status for all four requests and any wait for cache publication after cold status. It excludes server startup, auth and verification overhead between requests. The run establishes compatibility and verified cache use, with limited evidence for speed or capacity gains.

All eight retained-profile probes verified a real one-byte edit, exact restored mtime, default Git detection and native Git restore. Peers, source, cache and installed pack stayed unchanged. All eight edits crossed the original file ctime second. Two earlier ordinary trial attempts stopped at edit or restore assertions before recording exact status; the final runner records status and stat evidence. This result qualifies the later-second edit observations.

## Reproduce

Use a disposable APFS parent, the verified Apple Silicon T3 binary and archive, the Rust same-offset writer and the pinned WASM bytes. The asset OID and digest are checked by the runner.

```sh
python3 -B bench/btrfs-ranges/aligned-git-pack/mac-writer/t3/run.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" --writer "$SAME_OFFSET_WRITER" \
  --asset "$GHOSTTY_WASM" --scratch "$PRIVATE_APFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py)
