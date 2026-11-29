# Linux discovery cursor block I/O

This compares the original discovery build with the leaf-marker optimization plus atomic cursor replacement that leaves persistence to normal filesystem writeback.

| Flush schedule | Baseline writes | Candidate writes | Change in bytes | Change in ops |
|---|---:|---:|---:|---:|
| Once after completing the sweep | 933,888 B / 77 ops | 270,336 B / 19 ops | −71.1% | −75.3% |
| After every `maintain` call | 1,916,928 B / 147 ops | 1,286,144 B / 91 ops | −32.9% | −38.1% |

Reads matched within every pair. Both builds read 98,304 B in six ops per fresh-guest sweep and zero bytes from the primed fixture. An [initial I/O run](initial-io.json) measured 81,920 B in five ops in both fresh-guest arms and the same write totals. The earlier leaf-marker change with the original cursor sync calls had identical reads and writes to the baseline in the end-flush comparison. [Marker-only counters](marker-only.json)

## Method

Each pair used fresh, networkless QEMU/KVM guests and copies of the same private Btrfs image. Linux 7.2.15-4-omarchy exposed completed read/write operations and 512-byte sectors through `/sys/block/vdb/stat`. The OS and executables were on a separate virtual disk. The fixture held one watched root, 16 buckets and 256 empty terminal directories. The primed condition enumerated the tree, checked for absent markers and read existing state before measurement.

Four pairs per cache and flush schedule alternated build order. Each measurement started before the first `maintain` and ended after a fixture-only `syncfs`. The per-call schedule used `syncfs` to model separate commits between timer ticks and ran without timer delays. Both schedules charge all writes through the final flush. Counters include Btrfs metadata and cursor writes. A 1 MiB write and an evicted 1 MiB read verified each trial's counters. These counters measure the guest virtual block device.

Both builds finished in five calls and each final 73-byte cursor reported 4,096 allocated bytes. A separate `strace` audit matched every one of the 256 expected terminal marker lookups to one ENOENT result for each exact executable.

## Abrupt guest reboot

Two candidate guests had a durably watched root and registered repository. A new linked worktree near the end of each sweep was eligible for automatic enrollment. Each guest reported a changed cursor and zero device writes for its final unflushed pass. The harness immediately sent SIGKILL to QEMU and booted the same disk image in a new guest.

| Cursor recovered on reboot | Calls to finish discovery |
|---|---:|
| Missing | 5 |
| Older synced generation | 4 |

The watch and registry file hashes matched their pre-crash values on both reboots. Each resumed sweep kept the original repository registered and enrolled the new linked worktree. This exercises guest failure with a private image and intact host storage.

## Reproduce

Run on a KVM-enabled Linux host with Python 3, QEMU, a bootable kernel with built-in virtio block, ext4 and Btrfs drivers, `mkfs.ext4`, `mkfs.btrfs` and Git. Use a scratch directory that supports QEMU's direct I/O. The harness creates and removes its own disk images.

```sh
python3 -B bench/discovery-mount/leaf-markers/device/run.py \
  --baseline /path/to/baseline --candidate /path/to/candidate \
  --qemu /path/to/qemu-system-x86_64 --bios-dir /path/to/qemu-firmware \
  --kernel /path/to/vmlinuz --scratch /path/to/scratch --output results.json
```

The independent coverage audit can be repeated with `audit.py`, passing the same binaries, a `--strace` executable and a private `--scratch` directory on Btrfs.

[Trial counters, controls and executable hashes](results.json) · [Sweep audit](audit.json) · [Marker syscall records](audit.txt.gz)

## Downloaded RC4 and RC5 packages

The exact released x86_64 GNU/Linux binaries passed 16 matched pairs, four per cache and flush schedule. Both package archive checksums matched, and the tested binaries matched their archive members.

| Flush schedule | RC4 writes | RC5 writes | Byte reduction |
|---|---:|---:|---:|
| After the sweep | 999,424 B / 81 ops | 303,104 B / 21 ops | 69.7% |
| After every pass | 1,982,464 B / 151 ops | 1,351,680 B / 95 ops | 31.8% |

Both packages read 65,536 B in four ops after a fresh boot and zero bytes on the primed fixture. Both finished in five passes and checked all 256 leaves. RC5 recovered from both abrupt reboots, preserved the existing watch and enrollment, and registered the new linked worktree. [Release counters, archive hashes and recovery evidence](released.json)
