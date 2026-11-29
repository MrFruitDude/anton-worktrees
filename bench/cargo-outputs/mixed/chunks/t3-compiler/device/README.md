# Block-device I/O for one Rust compile

On a dedicated Linux guest ext4 device, the compressed archive reduced measured path reads from **15,784,960 B to 4,226,048 B** and writes from **20,386,816 B to 8,847,360 B**. The mounted path issued 11 reads and 44 writes across those phases. The native path issued 10 reads and 36 writes. This was plain `rustc` outside T3.

Each pair below is **bytes / completed operations** on the fixture device (`vdb`).

| Arm | Provision writes | Mount reads | Prewarm reads | Compile reads | Compile writes | Whole-path reads | Whole-path writes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Native | 15,817,728 / 18 | | | 15,779,840 / 5 | 4,569,088 / 17 | 15,784,960 / 10 | 20,386,816 / 36 |
| Mounted | 4,257,792 / 18 | 4,220,928 / 6 | | 0 / 0 | 4,571,136 / 16 | 4,226,048 / 11 | 8,847,360 / 44 |
| Primed | 4,255,744 / 17 | 4,220,928 / 6 | 0 / 0 | 0 / 0 | 4,573,184 / 17 | 4,220,928 / 6 | 8,847,360 / 46 |
| Mounted, archive reclaimed | 4,257,792 / 18 | 4,220,928 / 6 | | 3,635,200 / 64 | 4,573,184 / 17 | 7,861,248 / 75 | 8,849,408 / 45 |
| Primed, archive reclaimed | 4,257,792 / 18 | 4,220,928 / 6 | 4,007,936 / 26 | 0 / 0 | 4,573,184 / 17 | 8,233,984 / 37 | 8,849,408 / 47 |

Mount startup read the compressed backing file before the normal mounted compiler ran. With those pages resident, prewarm moved FUSE decoding ahead of compilation without saving device reads. After archive cache reclaim, prewarm moved device reads ahead of compilation too. It read more bytes than the unprimed compiler, using 26 operations compared with 64. Foreground link writes stayed close across the five arms. The write-byte reduction came from provisioning the 4,220,534-byte archive in place of the 15,778,882-byte library.

One run per arm used the order shown. The primed runs trained a 5,895,234-byte page-range profile on a separate read-only corpus mount before provisioning the measured disk. This also warmed the system compiler and linker. Raw measurements include phase wall time and user/system CPU for the supervisor and waited children, plus separate FUSE daemon CPU where it remained running. The run order, host load and compiler cache state limit timing comparisons.

## Boundaries and controls

- The measured target was a fresh, 256 MiB ext4 guest virtio device (`vdb`). Guest `/sys/block/vdb/stat` supplied completed request counts and sectors converted at 512 bytes each. Each phase ends with `syncfs` for that filesystem.
- A separate read-only corpus device (`vdc`) supplied the staged native library or archive and the mount tools. Whole-path corpus reads were 12,740,608 B and 33 operations for native, 7,104,512 B and 18 for mounted, and 7,821,312 B and 22 for primed. The file cache on this input device followed each arm’s natural sequence, including training when applicable.
- Host provisioning separately formatted the corpus, compiler and fixture images and copied the boot image. The recorded image wall times and sizes are outside the guest counters. Whole-path counts cover profile training where applicable, provisioning, driver and mount setup, prewarm, compilation and execution. The control and final hashing and cleanup sit outside those totals.
- Every 1 MiB positive control matched the written bytes and reported 1,048,576 read bytes across one or two requests after file-local eviction. The native library and initial archive backing had zero resident pages before their respective cold phases. The reclaimed variants also verified zero residency after a second file-local eviction. The host used rootless KVM with no networking or global cache flush.
- Every executable printed `98` and had SHA-256 `ca56123cd9bd717282c31081b9b31b6c9d8992362c6d0f57b06f30b19b59b88e`. Each arm verified the same library bytes, mode `0644`, guest UID/GID `0` and epoch mtime. The native fixture was staged with the archive view’s synthetic attributes. These counters cover the guest fixture and corpus block devices. Host SSD activity and the boot/toolchain devices are outside the measurement.

## Reproduce

The exact library is the release `zerocopy` artifact from [the recorded Cargo compiler corpus](../README.md), archived at `tree-00/target/release/deps/libzerocopy-b3fd1b6cf1382ff7.rlib`, with SHA-256 `289de6d3c59af546664ff84c12f05e6f13d21fefd8b6b0f3b5c2af53d7a62be3`. Extract it from the original corpus into disposable scratch with the published `anton-archive extract` command. The benchmark builds a separate single-file archive from that copy. The full recorded archive is a lab input.

Use x86-64 Linux with rootless KVM, QEMU and its firmware, a guest kernel with ext4, FUSE and virtio built in, the matching compressed OverlayFS module, and the Rust 1.99.1 toolchain used for the pinned library. Provide the released archive writer and the checkpoint CLI, mount and working-set binaries. The recorded run reused the prior Cargo seed benchmark’s ext4 boot image containing Python and the GCC linker stack. A separate smoke run verified the native and mounted arms with the minimal image generated by `prepare-boot.py` on x86-64 Arch Linux. Use scratch paths without whitespace or comma characters.

```sh
python3 -B prepare-boot.py --scratch "$SCRATCH" --output "$BOOT_IMAGE"
python3 -B run.py --artifact "$LIBRARY" --archive-cli "$ARCHIVE_WRITER" \
  --bin-dir "$CHECKPOINT_BINARIES" --boot "$BOOT_IMAGE" \
  --kernel "$KERNEL" --overlay-module "$OVERLAY_MODULE_ZST" \
  --qemu "$QEMU" --bios-dir "$BIOS_DIRECTORY" --rustc "$RUSTC" \
  --scratch "$SCRATCH" --output "$RESULT"
```

[Raw device counters, CPU, timings and hashes](linux-result.json)
