# Native EROFS and OverlayFS Cargo artifact control

This is a disposable Linux storage comparison on the 1,480-artifact Cargo inventory from the public Anton project. The source corpus contains 2,661,710,220 logical bytes and 415 distinct content hashes. The harness copies from verified blobs into 1,480 distinct regular files. The image preserves the relative layout under numbered fixture roots, with no original host roots, worktree names, or Git metadata included.

The EROFS base uses erofs-utils 1.9.4, Zstd level 3, 64 KiB physical clusters, compressed deduplication, and fragments. The package was extracted into private scratch and verified against the package database SHA-256. No package was installed. The EROFS project documents compressed deduplication and the Zstd compressor. [EROFS build options](https://erofs.docs.kernel.org/en/latest/mkfs.html)

```sh
mkfs.erofs -T0 --all-root --workers=1 -zzstd,level=3 -C65536 -Ededupe,fragments \
  mixed.erofs numbered-corpus/
```

The prepared image was mounted read-only as a virtio disk in an existing disposable Linux 7.2.15-4 KVM guest. This avoids relying on host loop-device permissions or FUSE. The fresh stock volume uses compressed Btrfs with data SINGLE, metadata DUP, noatime and zstd:3. Its whole-volume growth comes from Btrfs allocation counters after sync and remount. The image's ext4 allocation comes from its file block count. These storage accounting boundaries differ.

The guest verifies complete mounted bytes and hashes against a root-stripped manifest. The guest creates the stock volume by copying the authenticated image contents into distinct ordinary files. Random reads use the same seeded ranges, include open and pread, and check both filesystems. Warm tests prime both ranges and alternate read order. Cold tests drop guest page caches before each batch and do not establish the backing storage device's cache state.

OverlayFS mounts two different private upper/work pairs over the same native EROFS directory. The guest verifies mmap reads, compiler input, copy-up and isolated mode/data mutation. This small writable check uses one representative library, not all 1,480 artifacts. An overlay can copy a whole lower file on first write. The library copy-up cost is recorded separately from immutable base capacity. Worktree registration, T3 UI, and write-heavy Cargo workloads are outside this comparison.

## Results

| Measurement | Native EROFS | Stock compressed Btrfs |
| --- | ---: | ---: |
| Image logical bytes or whole-volume growth | 143,929,344 | 889,724,928 |
| Image file allocation on ext4 | 143,933,440 | n/a |
| Full hash-verified artifacts | 1,480 | 1,480 |
| Warm open + random range p50 / p95 | 14.1 / 57.7 µs | 12.9 / 60.6 µs |
| Guest-cold open + random range p50 / p95 | 1.65 / 11.54 ms | 1.56 / 7.08 ms |
| Guest-cold virtual-device read bytes | 43,130,880 | 46,723,072 |

The EROFS image packed in 51.4 s wall and 33.8 s CPU, after 53.0 s of local staging. The stock compressed Btrfs volume retained about 890 MB, **6.18×** the host file allocation of the EROFS image. This is a figure across distinct storage interfaces. The prior [one-hop read-only archive](../delta/README.md) occupied 88.27 MB on ext4 without a native filesystem interface. The EROFS image is about 1.63× larger and has native mount semantics.

Each writable overlay exposed its own 2,543,352 B copied-up library after a one-byte edit and kept the lower bytes unchanged. The two writes and syncs took about 150 ms and 72 ms. The guest compiler opened the real overlay library as a binary input via `include_bytes!` and produced an executable that verified its exact length and first byte. Direct `--extern` linkage of that existing library stopped at Rust E0514 because its producing compiler used a different metadata version. The two distinct zerocopy libraries also reported producer Rust 1.99.1, while the available guest compiler was 1.100.1. The mounted path passed compiler input reads. Direct relinking remains unverified. [Producer strings](compiler-match.json)

Only level 3 completed. The optional level-12 size cases were stopped to prioritize the native test. The cold and warm results are from one matched trial on a shared host.

## Reproduction

`build_images.py` stages a matching pinned inventory in private scratch. It records the mkfs flags, byte and block counts, times, and checksums. `guest.py` is the measured guest logic for an isolated KVM VM using a disposable boot disk with Python and Rust, a read-only EROFS disk at `/dev/vdb`, and a fresh Btrfs disk at `/dev/vdc`. Provide the guest kernel's EROFS and OverlayFS modules and the generated root-stripped manifest under `/bench`. The guest intentionally requires PID 1 and powers itself off on completion.

The definitive image is `zstd3-64k`. [Image measurements](images.json) record completed packs. [Guest measurements](native.json) record the native qualification. The first guest attempt stopped at a directory-sync error in the test runner after EROFS verification, corrected in the captured rerun.
