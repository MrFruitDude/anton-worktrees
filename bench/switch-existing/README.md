# Switching revisions inside an existing worktree

Ordinary Git performed all revision switches. The first switch took longer on both managed setups in this small test. Repeated switches changed direction between platforms.

| Four paired trials per host | First switch, stock / managed | Later switch, stock / managed | First-switch CPU, stock / managed |
|---|---:|---:|---:|
| Btrfs, background sharing | 111.0 / 184.8 ms | 40.3 / 49.5 ms | 92.6 / 96.5 ms |
| APFS, seeded creation | 101.8 / 147.6 ms | 87.4 / 81.1 ms | 96.9 / 95.8 ms |

Each arm started with an independent repository and a fresh linked worktree at the first revision. Each switch changed bytes in 32 of 256 public TypeScript files, changed an executable bit, and redirected a symlink. A local untracked file remained present. Every one of 64 switches returned the expected HEAD, content and modes. Git reported the same untracked file, and the source checkout remained intact. CPU measures the Git subprocess. Timers exclude the separate status and checksum checks. Those checks warm subsequent switch measurements, so the later column describes this schedule.

The Linux route used stock creation and the opt-in preview's tracked-file background worker before the first switch. The native Mac creation used a warmed ordinary seed with compression disabled. Cached creation hit in all four Mac trials. Both arms invoked the same absolute Git executable for every switch. Host load varied and each arm provides only four first-switch samples. These figures concern an already-created worktree. [Linux raw](linux.json) · [Mac raw](mac.json)

Generate the public 256-file archive using the [fixture builder](../apfs-compression/README.md#reproduce). Choose a scratch directory on native Btrfs or APFS. Use `--route background` for Btrfs and `--route seed` for APFS.

```sh
python3 bench/switch-existing/check.py --route background --pairs 4 \
  --parent "$SCRATCH" --fixture "$FIXTURE" --binary "$ANTON_BINARY" --output switch.json
```
