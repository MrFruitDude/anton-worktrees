# Cargo output sharing on a compressed Btrfs volume

The opt-in Cargo worker reduced settled volume growth by **33,472,512 bytes (73.4%)** in each of two pairs. Each guest held 136,782,980 logical artifact bytes across four Git worktrees. Worker writes increased by 2,125,824 to 2,494,464 bytes over the full window. These results apply to a selected duplicate-heavy corpus. [Raw samples and corpus manifest](results.json)

| Run | Adapter | Settled growth (B) | Full writes (B) | Full process CPU (s) | Drain writes (B) | Drain process CPU (s) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | Off | 45,608,960 | 50,511,872 | 0.999 | 2,744,320 | 0.093 |
| 2 | On | 12,136,448 | 53,006,336 | 1.599 | 4,902,912 | 0.116 |
| 3 | On | 12,103,680 | 52,572,160 | 1.184 | 4,837,376 | 0.230 |
| 4 | Off | 45,576,192 | 50,446,336 | 0.717 | 2,711,552 | 0.047 |

Settled growth is Btrfs physical data, metadata and system `disk_used` above the empty-volume baseline after a flush and remount. The full window covers fixture creation, registration, maintenance until idle and settlement. Drain covers maintenance through its flush. Reads and writes come from the guest `vdb` block counters. Each full window read 208,896 bytes. Every drain read zero bytes from `vdb` because the fixture had just been written and remained in cache. The raw results also include guest-wide busy CPU and elapsed time. Elapsed time varied from 1.63 to 11.23 seconds across the four guests.

Each tree had 43 real debug artifacts sampled from names and sizes with matching content in at least two original worktrees, plus two reproducible Rust reader controls. Each guest started with independent extent maps and encoded extents in all 180 artifacts. With the adapter on, the kernel accepted 101,927,347 logical bytes and 134 extra artifacts converged with their donors. The one-byte divergent fixture kept its checksum and original map. All guests returned the same post-remount manifest. Each passed 72 `ar t` checks and offline `cargo check` against both staged Rust control artifacts. The Cargo checks ran after the measurement window.

The trial used the same `strata-worktrees 0.3.0-alpha.2` binary at `0769849` with the Cargo switch off or on. Each run used a fresh 768 MiB Btrfs data volume (`single` data, `DUP` metadata, `compress=zstd:3`, `noatime`) in a networkless two-vCPU Linux 7.2.15-4 KVM guest. After an interruption following the first verified control, samples 2–4 used the same snapshot-backed boot image and guest program. Only the host runner gained resume support. The raw journal stores both runner hashes.

## Reproduce

Use a KVM host with a kernel that can boot from virtio without an initramfs, QEMU with its BIOS files, Btrfs and ext4 formatting tools, Python, Git, and a native Rust toolchain. Supply the pinned binary, a repository with sufficient matching real Cargo outputs, an empty private scratch directory and a new output directory.

```sh
python3 -B bench/cargo-outputs/device/run.py \
  --repo "$ARTIFACT_REPO" --binary "$EXPERIMENTAL_BINARY" \
  --qemu "$QEMU" --bios-dir "$QEMU_BIOS" --kernel "$GUEST_KERNEL" \
  --scratch "$PRIVATE_SCRATCH" --output "$RESULT_DIR"
```
