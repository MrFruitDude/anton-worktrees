# Read-only tmpfs hot lower

## Results

All 24 tmpfs compiler invocations made zero FUSE payload reads of the hot library. The archive control served 5,895,234 B in 51 FUSE requests per compile, even after its decoder cache stopped doing archive reads and zstd decodes. A separate 65,986-byte Cargo metadata file continued to read from FUSE on every tmpfs trial. All 72 builds produced byte-identical executables and exact `98\n` stdout. [Raw samples](result.json)

| Elapsed medians | Native ext4 | Archive with block cache | Tmpfs hot lower |
| --- | ---: | ---: | ---: |
| First compile and link | 53.64 ms | 72.77 ms | 54.25 ms |
| Later compile and link | 52.78 ms | 57.91 ms | 57.06 ms |
| First command to terminal result | 94.67 ms | 114.14 ms | 94.96 ms |
| Later command to terminal result | 93.43 ms | 99.63 ms | 98.46 ms |
| First file open | 16.05 µs | 152.91 µs | 164.63 µs |
| Later path open and first 4 KiB | 14.63 µs | 111.68 µs | 126.14 µs |
| First full open and read after 4 KiB probes | 1.98 ms | 30.69 ms | 2.42 ms |
| Later full open and read after 4 KiB probes | 1.60 ms | 26.58 ms | 2.21 ms |

The paired first compile was 13.64 ms faster at the median with tmpfs than with the archive. Later compiles were 2.32 ms faster at the paired median, with differences from 15.76 ms faster to 28.88 ms slower. Later terminal result times differed by 0.01 ms at the paired median. Small opens remained slower than native, and later open-plus-4-KiB was slower at the median than the archive arm.

Hydration read 15,778,882 B through FUSE once. Creating and checking the four copies took 277.08 ms, with separate source FUSE startup (26.38 ms) and sealing (10.95 ms). The four files allocated 63,127,552 B (60.20 MiB) of tmpfs data, subject to the kernel's swap policy. All hydration happened before the measured trials. Median per-arm target preparation was 238.76 ms for native copy and sync, 32.83 ms for archive mount and attach, and 32.44 ms for tmpfs-plus-archive mount and attach using the already hydrated layer.

Exact bytes, ordinary modes, mapped owners, nanosecond mtimes, parent directory attributes and single-link file identities passed on all four paths. In the unbuffered control, each arm kept the same device, inode and link count through a write and rename. The old descriptor saw the write, while the sibling and tmpfs lower kept their hashes. The retained native rename also reopened correctly with the tmpfs mount removed. These controls cover local x86-64 ext4 and one hot library workload.

## Method

This x86-64 Linux experiment mounts four independently identified copies of the same 15,778,882-byte Rust library in tmpfs. Each copy is the first lower for one OverlayFS target. The compact FUSE archive is the second lower, and the existing writable upper remains on ext4. An additional real 65,986-byte Cargo metadata file stays in FUSE and tests cold fallback.

The controller reads one verified library from the current immutable archive generation, copies it to the four tmpfs inodes, and verifies each copy and its attributes. It keeps a read-only bind view after removing the writable mount alias. The direct util-linux tmpfs remount hit an unmapped UID in the private namespace. The read-only bind passed an attempted-write control.

Independent T3 profiles run the same Rust consumer across four separate worktrees. The native arm uses regular ext4 copies. The archive arm uses the released checkpoint mount with its decoded-block cache. The tmpfs arm uses the same generation and ext4 writable layers with a tmpfs path above FUSE. Native copies and tmpfs staging can leave their pages resident. The archive backing pages may be cached, while each test opens a fresh archive daemon. Six triplets cover all three-arm orderings.

A separate local probe starts from new native copies or a fresh overlay attach and measures open and first 4 KiB read across all four paths. It then opens and reads the whole file through each pathname. The controller hashes the result outside the timed read. The tmpfs pages stay staged across phases. The comparison covers ordinary staged native copies, fresh per-mount FUSE file pages, and explicitly hydrated tmpfs.

The compatibility check mutates one file through the writer's normal path, then renames it. It observes file identity before and after copy-up and rename, link count, and a sibling. The supplemental unbuffered probe uses `pread` to avoid Python buffering and verifies the retained rename with an archive-only restart.

## Reproduce

Use the recorded Cargo inventory, downloaded Linux alpha.3 tools, packaged T3 and its matching Rust compiler. The runner needs disposable ext4 scratch, unprivileged namespaces, FUSE, OverlayFS, and room for the tmpfs data. Scratch, mounts and profiles are removed on normal completion.

```sh
python3 -B verify.py --writer "$ARCHIVE_WRITER" --packer "$CHECKPOINT_PACKER" \
  --mount "$CHECKPOINT_MOUNT" --t3 "$T3" --rustc "$(rustup which rustc)" \
  --inventory "$INVENTORY" --scratch "$SCRATCH" --output result-new.json
python3 -B verify_demotion.py --writer "$ARCHIVE_WRITER" --packer "$CHECKPOINT_PACKER" \
  --mount "$CHECKPOINT_MOUNT" --inventory "$INVENTORY" --scratch "$SCRATCH"
```
