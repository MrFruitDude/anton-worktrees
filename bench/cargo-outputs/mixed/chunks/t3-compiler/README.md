# Rust compile through a packaged T3 terminal

![First builds and the six paired changes after including preload time](terminal-builds.png)

## Results

Packaged T3 `0.1.14-nightly.20261127.5345` completed six triplets covering all arm orders on Linux ext4. Each arm used six independent profiles, with one first build and three repeats per profile. Times are medians in milliseconds.

| Arm | Terminal open | First command to marker (range) | First compile and link (range) | Repeat command to marker | First compile lower reads |
| --- | ---: | ---: | ---: | ---: | ---: |
| Native ext4 | 38.70 | 138.43 (124.32–514.37) | 96.67 (81.97–463.77) | 96.76 | n/a |
| On-demand mount | 38.69 | 149.56 (115.31–277.41) | 74.29 (70.73–167.24) | 101.04 | 51 |
| Primed mount | 41.17 | 108.43 (93.19–208.77) | 61.80 (49.59–91.08) | 104.46 | 0 |

The independent T3 training profile learned 1,440 pages across 32 spans in one release `.rlib`. Priming took 22.01 ms median (21.03–42.08 ms) and read 5,895,234 lower bytes in 49 requests per profile. Each on-demand first compile read those same bytes in 51 requests. All 24 primed compiles read zero lower bytes. All 18 on-demand repeats read zero lower bytes.

Charging priming, the paired first command-to-marker median was 19.20 ms faster than on demand, with three of six faster and a range from 66.25 ms faster to 77.56 ms slower. For compile and link alone, the paired median including priming was 1.97 ms slower. First-command latency varied substantially across profiles.

Target setup was outside the reported command times. Native target copy and the dependency eviction step took 3.93 s and 0.61 s median. FUSE initialization took 365 ms on demand and 370 ms in the primed arm. Attaching all overlays took about 8 ms median. Profile reopening, terminal attach, and shell readiness are recorded separately.

All 72 measured commands produced the same executable SHA-256 and exact `98\n` stdout. Every arm verified all 501 artifact hashes and four clean Git worktrees. Mounted arms had empty uppers and zero decode errors. All measured profiles were removed. [Raw measurements](linux-result.json)

## Method

The packaged T3 CLI provisions four Git worktrees in a new disposable profile per arm. The controller restarts T3 with local synthetic thread records tied to the provisioned worktrees. An authenticated loopback WebSocket opens a real PTY using `terminal.open`, subscribes with `terminal.attach`, and sends a fixed command using `terminal.write`. The same PTY emits an explicit result marker and is closed using `terminal.close`. The command checks its working directory and compiles from there using the normal `rustc --extern` path.

The three measured arms expose identical bytes in all 501 target paths, including 32 recorded checkpoint replacements. The native arm copies artifacts to ext4 and syncs and advises eviction for the selected dependency directory. The on-demand arm mounts a fresh checkpoint-aware FUSE lower under OverlayFS. The primed arm uses a fresh mount and runs the suppressed-readahead helper with a page profile learned from a separate packaged T3 terminal compile. FUSE backing storage may already be in host cache after setup. Priming moves reads ahead of compiler demand.

Terminal open, attach, shell readiness, command-to-result marker, compiler and linker wall time, executable wall time, and target setup are tracked separately. Command-to-marker starts at the local WebSocket write and includes shell dispatch, the Python wrapper, compilation, execution, hash calculation, and terminal output transport. The result marker carries the exact executable stdout and SHA-256. The wrapper brackets compiler and executable work with separate FUSE snapshots. Git cleanliness and full payload hash verification follow measurement.

Fresh home and XDG directories hold test state. The isolated network namespace has only loopback. No provider or model session is started. The fixture uses the terminal RPC path directly.

## Reproduce

```sh
python3 -B run.py \
  --t3 "$T3" --inventory "$INVENTORY" --archive "$ARCHIVE" \
  --tool "$CHECKPOINT_PACKER" --mount-binary "$CHECKPOINT_MOUNT" \
  --study "$WORKING_SET_STUDY" --rustc "$(rustup which rustc)" \
  --scratch "$SCRATCH" --output linux-result.json
```
