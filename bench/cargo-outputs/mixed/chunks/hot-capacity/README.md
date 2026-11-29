# Retaining a hot Rust library

![Retained Btrfs storage for zero, one or four native library paths, alongside the first compiler timings on ext4](hot-library.png)

Four worktrees share the compiler’s selected `libzerocopy-b3fd1b6cf1382ff7.rlib`. Keeping it native in all four via Btrfs reflinks costs **5,558,272 additional occupied bytes**. One kernel-written native copy costs **5,492,736 bytes**, and four independent kernel-written copies cost **21,905,408 bytes**.

| Retained hot paths | Offline image bytes | Kernel-mounted image bytes | Kernel-mounted increase |
|---|---:|---:|---:|
| 0 | 76,283,904 | 76,283,904 | 0 |
| 1 native copy | 81,559,552 | 81,776,640 | 5,492,736 |
| 4 independent native copies | 97,288,192 | 98,189,312 | 21,905,408 |
| 4 native paths via reflinks | | 81,842,176 | 5,558,272 |

The offline column uses the [historical sizing method](../recorded-resizes/README.md). Compared with the historical 848,605,184-byte native corpus, the one-copy offline arm is 10.40× smaller and the four-copy arm is 8.72× smaller. The unpromoted fixture reproduced the historical metadata checkpoint byte-for-byte and had the same occupied data bytes plus 32 KiB of metadata. Each kernel-mounted arm starts with a copy of this run’s unpromoted image. All images use 5 GiB sparse files, single data, duplicate metadata and Zstandard level 3. Occupied totals include data, system and both metadata copies.

The reflink arm writes the first copy and creates three more with `cp --reflink=always`. The offline extent tree then shows 110 data extents with four references and 5,427,200 occupied data bytes across those extents. That matches the entire data increase. The three extra paths account for another 65,536 bytes of metadata relative to the one-copy mounted arm.

Each library is 15,778,882 bytes with SHA-256 `289de6d3c59af546664ff84c12f05e6f13d21fefd8b6b0f3b5c2af53d7a62be3`. The benchmark selects all occurrences in the replay, in trees 00, 03, 10 and 11, using the [compiler-read experiment’s](../compiler-reads/README.md) exact selection. The unpromoted, one-copy and four-copy ext4 OverlayFS views each verified all 1,480 paths by size and hash and ran Git clean, dirty and restore checks in all 12 worktrees. All hot files on the Btrfs images matched their staged bytes and ordinary metadata. Through OverlayFS, the selected paths kept mode `0644`, mapped ownership and nanosecond mtime. Listing xattrs returned `ENOTSUP` on the historical archive paths and an empty list on the promoted paths.

Archive extraction into ext4 took 0.51–1.37 s per file, with a 0.61 s median. Copying the same bytes directly from the recorded native source into ext4 took 0.24–1.47 s, with a 0.83 s median. Both measurements include writing the full file, setting ordinary metadata and syncing it. Four paired trials alternated order under uncontrolled cache and host load. The capacity and staging timings measure this library and fixture.

## Reproduction

Use the [recorded resize inputs](../recorded-resizes/README.md), metadata checkpoint binaries and saved compiler result. Run from this directory with Linux user and mount namespaces, FUSE, OverlayFS, Btrfs tools and the pinned local Debian image recorded in the JSON. The runner briefly uses network-disabled privileged containers for loop mounts of its own disposable images.

```sh
python3 -B run.py \
  --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --base-mount "$BASE_MOUNT" --tool "$CHECKPOINT_PACKER" \
  --mount-binary "$CHECKPOINT_MOUNT" \
  --compiler-result ../compiler-reads/linux-result.json \
  --scratch "$SCRATCH" --output "$SCRATCH/hot-capacity.json"
```

[Raw Linux measurements](linux-result.json)
