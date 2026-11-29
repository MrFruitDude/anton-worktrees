# Native targets versus a mounted generation in T3

## Results

Across four matched pairs, native targets opened and read faster. Mounted targets took less per-trial preparation once the generation existed. All 32 T3 builds produced identical executables and exact `98\n` stdout. All four independently created paths in each arm passed byte, metadata and Git checks. [Raw measurements and release hashes](downloaded.json)

| T3 elapsed milliseconds, median (range) | Native | Mounted with block cache |
| --- | ---: | ---: |
| First compile and link | 53.52 (50.92–144.74) | 90.63 (70.92–165.41) |
| Later compile and link | 54.57 (50.40–164.25) | 72.01 (55.05–149.35) |
| First command to terminal result | 95.15 (91.88–238.60) | 169.61 (111.49–282.83) |
| Later command to terminal result | 96.35 (91.44–229.82) | 121.39 (95.22–246.83) |

Within matching pairs and path positions, the mounted compile took 20.24 ms longer at the first-build median and 5.53 ms longer on later builds. Later command-to-result time was 5.18 ms longer at the paired median, with differences from 29.77 ms faster to 99.19 ms slower. Each later mounted compile performed zero stored archive reads and zero zstd decodes, while FUSE still served 5,895,234 B in 51 requests for that inode.

| Independent file probe, median (range) | Native | Mounted with block cache |
| --- | ---: | ---: |
| Open on the first path | 32.78 µs (24.91–54.59) | 236.18 µs (151.73–496.70) |
| First path, open and read 4 KiB | 43.78 µs (35.54–69.23) | 363.29 µs (290.96–790.34) |
| Later distinct paths, open and read 4 KiB | 17.27 µs (14.64–26.72) | 130.10 µs (98.22–358.34) |
| Full library open and read after the prefix probe | 1.94 ms (1.56–5.88) | 37.12 ms (25.96–78.65) |

Copying and syncing four native libraries took 338.22 ms median. Opening the existing generation and attaching four overlays took 46.60 ms median. The fixture's one-time archive, metadata and seed preparation took 4.00 s, followed by 267.53 ms for mount, edit and detach, and 271.40 ms for close. T3 server startup and worktree RPCs preceded target preparation. Terminal open and attach use separate timings in the raw file.

## Method

This compares the same four real Rust library paths on native ext4 and a current generation mounted with the downloaded alpha.3 decoded-block cache. Each arm started a fresh packaged T3 profile, then compiled and ran the same consumer from separate terminals in four independently created Git worktrees. Pair order alternated and the first worktree rotated. A real metadata-only close produced the managed receipt while keeping library bytes equal in every worktree. [Published alpha.3 kit](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.3)

The native targets are ordinary copies created without reflinks and synced before use. The OS could retain their pages. The managed arm opened a new FUSE daemon and attached fresh mounts, with no artifact payload read before each compile series. The backing archive could already be cached. This compares the paths as staged, with an uncontrolled host page cache.

An independent read series recreated the native files or remounted the managed generation. A local controller opened and read the first 4 KiB of each file. After all four prefix reads, it timed opening and reading the full 15,778,882-byte library from each path. Open, read, and hash verification are separate. The fresh inodes give these probes their own file pages. Preparation, T3 worktree RPCs, profile startup, and terminal open/attach are tracked separately.

## Reproduce

Use the downloaded generation-aware checkpoint bundle, the recorded Cargo inventory, packaged T3 and the matching Rust compiler. The runner creates disposable worktrees and profiles in private Linux namespaces with loopback networking.

```sh
python3 -B verify.py --writer "$ARCHIVE_WRITER" --packer "$CHECKPOINT_PACKER" \
  --mount "$CHECKPOINT_MOUNT" --t3 "$T3" --rustc "$(rustup which rustc)" \
  --inventory "$INVENTORY" --scratch "$SCRATCH" --output downloaded-new.json
```
