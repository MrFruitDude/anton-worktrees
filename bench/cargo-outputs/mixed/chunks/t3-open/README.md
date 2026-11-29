# Packaged T3 with checkpoint-backed Cargo outputs

All 64 browser clicks reached the expected thread and its visible final message. No watched artifact received an open or access event during navigation. Both checkpoint trials recorded zero FUSE reads and bytes during those clicks. This fixture shows that static thread navigation can bypass archived artifacts. The click timing differences cannot be attributed to artifact storage.

| Trial | Ignored `target/` backing | First visit median | Warm median / p95 | Target setup before clicks |
|---|---|---:|---:|---:|
| 1 | Native | 684.3 ms | 187.9 / 601.2 ms | 9.48 s |
| 2 | Checkpoint | 453.3 ms | 103.9 / 146.1 ms | 392.4 ms |
| 3 | Checkpoint | 219.2 ms | 73.3 / 96.8 ms | 393.3 ms |
| 4 | Native | 413.7 ms | 73.6 / 97.2 ms | 11.31 s |

Each trial used four first visits and 12 warm clicks. With 12 samples per trial the nearest-rank p95 is the maximum. T3 HTTP readiness after profile restart took 1.71–1.90 seconds before target setup. Checkpoint setup took 385–386 ms to start FUSE and 7–8 ms to attach four overlays. Native setup physically copied the fixture. The separate one-off checkpoint preparation took 2.09 seconds once the base archive existed, including 1.44 seconds to pack the 27,862-byte sidecar. These are fixture setup costs. No live mount transition occurred.

## Real artifact reads

After the clicks, each trial opened four real Rust `.rlib` files and read a 4 KiB window across a page boundary. Each first checkpoint read caused one FUSE read. The probe compared the returned bytes to the selected recorded artifact and repeated each read 32 times. The same inotify watches reported 132 opens and 132 accesses per trial during these reads.

| Backing | First open, read and close median (range) | Warm median / p95 |
|---|---:|---:|
| Native | 317 µs (23–4,165 µs) | 5.19 / 7.35 µs |
| Checkpoint | 213 µs (174–280 µs) | 7.49 / 8.37 µs |

The first reads were the first measured reads through each worktree path. The host page cache was uncontrolled, including the native copy and checkpoint preparation. These samples do not establish device-cold latency, an advantage on first reads, or build throughput.

## Method

Linux 7.2.15 on ext4 ran packaged T3 `0.1.14-nightly.20261127.5345` and Chromium 158 in private user, mount and loopback-only network namespaces. Each fresh T3 profile created four ordinary Git worktrees through WebSocket RPC. The existing browser harness navigated four synthetic threads with 80 messages each. Only ignored `target/` paths changed between arms.

Both arms exposed all 501 recorded Cargo artifact paths from the first four worktrees, with 32 recorded equal-size replacements and 930,061,893 logical bytes per trial. Every path passed SHA-256 verification in every trial. All four worktrees stayed clean and both checkpoint uppers stayed empty. The disposable profiles and scratch were removed. [Raw results](result.json)

## Reproduce

Use the original pinned [recorded-replacement inventory and V5 base](../recorded-replacements/README.md), their recorded artifact files, and the compatible legacy checkpoint CLI and mount daemon. This runner reuses the repository's browser harness. Choose a short scratch path on a filesystem with room for the disposable fixtures.

```sh
python3 -B run.py --t3 "$T3" --inventory "$INVENTORY" --archive "$V5" \
  --tool "$CHECKPOINT_CLI" --mount-binary "$CHECKPOINT_MOUNT" --scratch "$SCRATCH" --output result-new.json
```
