# Rust compiler reads through a Linux worktree

## Results

Compile and link time in milliseconds. Each arm has six first builds and 30 repeat builds.

| Arm | First median (range) | Repeat median (range) | Lower payload reads per first build |
| --- | ---: | ---: | ---: |
| Native ext4 | 109.13 (82.87–883.49) | 50.81 (48.69–53.03) | Native filesystem |
| Fresh checkpoint mount | 76.99 (71.37–90.36) | 51.55 (48.98–58.66) | 51, returning 5,895,234 bytes |
| Checkpoint with native upper artifact | 50.07 (49.39–67.26) | 50.95 (47.87–69.93) | 0 |

The native upper artifact served all 36 builds with zero lower payload reads. Staging took 13.52 ms median (5.30–22.07 ms). Staging plus the first compile/link took 68.11 ms median and finished sooner than the corresponding fresh checkpoint first build in five of six triplets. Both mounted arms recorded zero lower reads on all repeats.

Median FUSE startup and OverlayFS attachment were about 364 ms and 21 ms in both mounted arms. Copying the complete native target corpus took 23.75 s median. The native dependency sync and eviction advice took a further 0.70 s median. These are setup measurements for fresh test instances. The mount's backing archive was eligible to remain in cache after setup, so the first-build timings describe the specific cache states measured here.

All 108 builds compiled, linked, and executed successfully. Every executable had the same SHA-256 and printed exactly `98\n`. All 1,480 target hashes and 12 clean Git statuses were verified after each arm. The mounted arms had zero decode errors and retained the expected number of upper files (zero or one). Execution took 0.82 ms median across all samples. [Raw measurements](linux-result.json)

## Method

This compares a real Rust compile and link from three target paths on ext4 with Linux OverlayFS and FUSE. All arms expose the same 1,480 Cargo artifacts across 12 Git worktrees, including 101 checkpoint replacements. The explicit dependency is one unmodified 15,778,882-byte release `zerocopy` archive from the recorded corpus.

- **Native** uses freshly copied ext4 target files. Files in the selected dependency directory were synced and advised out of page cache before the first build.
- **Mounted** uses a fresh checkpoint-aware FUSE daemon and fresh OverlayFS targets with empty uppers.
- **Native hot** uses the same fresh mounts with only the selected archive materialized as an ordinary file in its private ext4 upper. The copy preserves the lower file's mode and modification time. Its page cache may retain the staging write.

The six triplets cover all six arm orders. Each arm does a first build and five repeat builds from the corresponding Git worktree. A new executable is compiled and linked each time and then executed. Setup, executable execution, hashing, and Git checks are measured separately or outside compile/link wall time. The first-build comparison is fresh worktree or mount state. The archive backing pages, executable toolchain, and OS caches could already be resident. Native page-cache eviction is advisory and covers the selected dependency directory.

The isolated user, mount, and network namespaces are disposable. Each mounted arm logs compiler and executable FUSE counter deltas. The daemon uses `--no-open`, which lets Linux skip later OPEN requests after the initial response. A zero READ delta measures lower payload bypass for this workload. Linux child resource counter `inblock` counts filesystem input operations.

Reproduce with the pinned archive, inventory, metadata checkpoint packer and metadata-aware mount helper. The JSON records content hashes for those inputs and the runner.

```sh
python3 -B run.py \
  --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --tool "$CHECKPOINT_PACKER" --mount-binary "$CHECKPOINT_MOUNT" \
  --rustc "$(rustup which rustc)" --scratch "$SCRATCH" \
  --output linux-result.json
```
