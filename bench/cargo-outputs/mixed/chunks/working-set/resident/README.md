# Skip preads of resident pages

The opt-in Linux `warm-missing` command queries residency before issuing preads. It reads contiguous missing runs from the same saved byte ranges. It trusts `mincore` only for caller-owned, regular files on a read-only FUSE filesystem. Other inputs and a failed residency query keep the current read behavior. The helper still returns the profile's logical byte count.

The residency check adds one read-only mapping and a bounded residency vector per profiled file. It does not pin memory. A page can be reclaimed between the query and the compiler's first access, which can move a read back into the compiler.

## Method

The runner trained on a real Rust 1.99.1 compile and link using a Zerocopy library in a private worktree above the two-hop FUSE archive. It started four counterbalanced pairs per cache condition on independent mounts. Initial residency used the exact trained ranges, half of those pages, or an untouched lower. The runner checked the initial resident page set and replaced any failed setup before timing. It recorded residency changes, FUSE bytes and request counts after measuring either verb. It kept those samples even if the resident set changed.

Both verbs used the same installed helper and loaded the same local syscall counter to count successful userspace pread bytes and calls. Timing includes that small measurement cost. FUSE counters report served payload separately. Rustc ran without the interposer. Every sample checked the whole dependency hash and the executable output and SHA-256. The dependency hash check ran after timing since it would otherwise populate additional pages. The lab did not flush the archive backing-device cache.

## Installed helper results

| Initial residency | Pread bytes, exact / missing | Pread calls, exact / missing | FUSE payload, both modes | Median helper wall time, exact / missing |
| --- | ---: | ---: | ---: | ---: |
| Cold | 5,895,234 / 5,895,234 | 49 / 49 | 5,895,234 B | 24.86 / 26.42 ms |
| 720 of 1,440 pages | 5,895,234 / 2,946,114 | 49 / 25 | 2,946,114 B | 12.36 / 15.93 ms |
| All 1,440 pages | 5,895,234 / 0 | 49 / 0 | 0 B | 2.06 / 1.38 ms |

All 24 compiles issued zero FUSE reads. Every warm step reproduced the exact profile page set, and every executable matched its expected output and reference hash. The FUSE payload was identical in every pair. One partial-residency pair had one additional FUSE request with `warm-missing`; both served the same bytes. All other request counts matched.

The median paired helper change was 2.86 ms slower cold, 4.68 ms slower when half resident, and 0.75 ms faster when fully resident. Fully resident client CPU fell by a paired median 0.65 ms. This is a single-profile measurement on a shared host.

Both existing commands reported and read 5,895,234 profile bytes with zero `mincore` calls. On fresh mounts, `warm` served 7,103,554 FUSE bytes and `warm-exact` served 5,895,234 B, matching the earlier behavior. With an injected `mincore` failure and on a native filesystem, the new command performed all 49 preads. The wrong-generation control failed before any pread or FUSE request.

## Reproduce

Build the working-set crate and run the qualification with its installed helper. The runner also needs the pinned archive and inventory, matching checkpoint tools and compiler, private Linux FUSE/OverlayFS support, and a C compiler for the measurement shim.

```sh
python3 -B run.py --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --tool "$CHECKPOINT_PACKER" --mount-binary "$CHECKPOINT_MOUNT" \
  --study "$WORKING_SET_HELPER" --rustc "$(rustup which rustc)" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```

[Runner](run.py) · [Raw results](result.json)
