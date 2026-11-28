# Btrfs snapshot checkout experiment

An isolated Btrfs experiment tested snapshots of a Git-managed seed across different commits and sparse profiles. After reconstructing the target index and refreshing its stat entries through native Git, eight snapshot-based worktrees used **16.03 MB** above empty versus **26.69 MB** for stock Git in two reversed pairs. The count includes the source, working files, Git catalog and indexes, the snapshot seed, and filesystem metadata. Create CPU increased. This experiment is separate from the Anton release.

Eight targets covered three commits and three sparse profiles. The fixture included a symlink, executable mode changes, content changes, an addition and a deletion, and 2,192 tracked entries across the final targets. Every fresh guest mounted a dedicated plain Btrfs device with single data and duplicated metadata. Payloads and history were generated identically in each guest.

## Checkout and retained capacity

| Mean of two reversed runs per arm | Stock Git | Snapshot + native index refresh |
| --- | ---: | ---: |
| Data bytes over empty | 21,598,208 | 11,608,064 |
| Metadata bytes over empty | 5,095,424 | 4,423,680 |
| System bytes over empty | 0 | 0 |
| Total bytes over empty | 26,693,632 | 16,031,744 |
| Source setup including flush, elapsed | 0.687 s | 0.841 s |
| Additional seed setup including flush, elapsed | — | 1.270 s |
| Eight creates, elapsed | 1.391 s | 5.483 s |
| Eight creates, process CPU | 0.420 s | 0.569 s |
| Eight first statuses, elapsed | 0.214 s | 0.118 s |
| Eight first statuses, process CPU | 0.084 s | 0.039 s |

The stock route used `git worktree add --no-checkout`, native cone sparse setup and `git reset --hard`. The snapshot route still registered each worktree through Git. It snapshotted a separate registered seed, replaced the copied Git pointer with the target's own pointer, generated a fresh index through native Git, re-established sparse entries and refreshed the target stat cache. An ordinary Git switch then applied the requested revision and sparse paths. The separate seed and all Git admin files remained on the measured device.

Capacity sums Btrfs data, metadata and system used counters after a synchronized unmount and remount, less the same empty-device baseline. A common unchanged 32 KiB file matched the registered seed's physical extent map in all eight targets of both snapshot runs. None of the stock targets matched the ordinary source file's physical map. The file is a sharing witness. The metadata values measure all filesystem metadata, including Git administrative files. [Matched refresh trials](refresh.json)

A separate snapshot control rebuilt the index and called native hard reset without refreshing the target's stat cache. It used 29.93 MB including the seed, versus 26.69 MB with stock Git. Its data count increased by exactly the seed's data footprint. This control exercised the same commit and sparse schedule. [Hard-reset control](reset.json)

## Process cost and edit checks

Two supplemental reversed pairs recorded each creation command. Stock launched three Git commands per target. Snapshot launched eleven Git commands plus one Btrfs command. Across eight snapshot creates, native index refresh averaged 1.800 s elapsed and 0.195 s process CPU. The Btrfs snapshot calls averaged 1.291 s elapsed and 0.024 s process CPU. Together those stages accounted for about two thirds of snapshot create wall time. Git registration CPU was similar at about 0.022 s snapshot and 0.023 s stock. The command profiles include subprocess startup and work. They do not isolate launch overhead. Stock reset elapsed time varied substantially and changed the direction of the wall comparison in the supplemental batch. [Profiled runs](profile.json)

Every run checked the target commit, tracked modes, symlink target, content, and clean first Git status. Default Git detected a same-size edit immediately after its nanosecond mtime was restored, with peer, source and seed bytes unchanged. The edit was made after the original index and file timestamps had aged. In each supplemental guest, later per-call `core.trustctime=false` and later `core.checkStat=minimal` each missed their own immediately probed restored-mtime edit in **both** routes. Default Git detected both afterward. The override probes used `GIT_OPTIONAL_LOCKS=0`. Restoring the edited files returned clean status. Ordinary Git removed the selected linked worktree in every run.

This prototype tested fresh synthetic history in single-user disposable guests. It did not establish interruption recovery, concurrent use or support for other checkout configurations.

## Existing inherited compression result

The separate queue study already tested a Btrfs parent directory with inherited `+m` (no compression). A default new SQLite file inherited no compression. An explicit zstd property persisted after every remount and reduced rebuilt data allocation from 52,326,400 to 6,713,344 bytes in both matched pairs. That evidence applies to the worker database. [Method](../queue-compression/README.md) · [Prior raw observations](../queue-compression/results.json)

## Reproduce

Run from the repository root on Linux x86-64 with KVM, QEMU, Btrfs and ext4 tooling, Git, Python 3.11 or newer, and a readable kernel that boots the dedicated Btrfs disk. The runner builds synthetic history inside sequential networkless guests. It checkpoints each completed guest. The current runner profiles individual commands and performs the extra stat-override probes. Use `--snapshot-index reset` to exercise the earlier hard-reset control with these probes enabled.

```sh
python3 -B bench/btrfs-snapshot-metadata/run.py \
  --bench bench --qemu "$QEMU" --kernel "$KERNEL" --bios-dir "$QEMU_BIOS" \
  --pairs 2 --output "$OUTPUT"
```

[Host runner](run.py) · [Guest fixture and checks](guest.py)
