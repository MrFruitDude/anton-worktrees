# Native Git index reflink compatibility check

The small control found two false-clean results and stopped before the public corpus timing. A native Git 2.56.0 index from a read-only Btrfs seed was reflinked into a separate target index, preserving the original index mtime for Git's racy-clean checks. Native sparse setup and checkout switched each target to another commit. The probe modified a path unchanged across those commits. Both routes used identical sequential commands and per-call status probes with optional index writes disabled.

| Same-size edit | Git status configuration | Stock Git | Snapshot with reflinked index |
| --- | --- | --- | --- |
| Immediate, original ns mtime restored | Default | Modified | Modified |
| Immediate, original ns mtime restored | `core.trustctime=false` | Modified | Clean |
| Immediate, original ns mtime restored | `core.checkStat=minimal` | Modified | Clean |
| Delayed, original ns mtime restored | Either override | Clean | Clean |
| Immediate or delayed, new mtime | All five probes | Modified | Modified |
| Staged, original ns mtime restored | All five probes | Staged change | Staged change |

The “immediate” case performed no deliberate sleep. The delayed case waited 1.05 s. The full index had split index, fsmonitor and untracked cache disabled. The tested 327-byte snapshot file matched the seed inode, ctime and mtime. Its Btrfs device ID differed, while the target index retained the seed's cached device ID. The stock index cached its own file's new inode and timestamps. The observed results are a compatibility counterexample from one small guest and provide no large-corpus timing evidence.

Each case verified clean status before editing, unchanged source and seed bytes during editing, stage behavior where applicable, clean restoration, Git object and mode verification, an independent target index, an unchanged seed index, and ordinary native Git removal. [Small guest raw observations](results.json) · [Small guest probe](guest.py) · [Host runner](run.py)

For the immediate counterexample, stock creation plus first status took 0.247 s elapsed and 0.054 s process CPU. The reflink route took 0.266 s elapsed and 0.057 s process CPU. The respective virtual-device writes were 1,933,312 and 540,672 bytes during those calls, before a final flush. These single-guest counters describe writes in the timed calls. They do not measure retained storage or establish a general speed difference.

Run from the repository root with Linux KVM, QEMU, a readable kernel, Git, btrfs-progs, ext4 tools and Python 3.11 or newer:

```sh
python3 -B bench/btrfs-snapshot-metadata/index-clone/run.py \
  --bench bench --qemu "$QEMU" --kernel "$KERNEL" \
  --bios-dir "$QEMU_BIOS" --output "$OUTPUT"
```

## Reversed run and retained allocation

A second guest tested the reflink route first and repeated the same procedures at fresh timestamps. Both immediate false-clean results reproduced. In this guest the delayed restored-mtime probes also detected the edit in stock and missed it in the reflink route under both overrides. The default detected every edit in both guests. The override comparison can depend on the timestamps of the checkout and index.

After the edit tests, the second guest created and removed one additional linked worktree for each method. The original source, shared Git catalog and read-only seed were already present in each case. Retained increments are Btrfs data plus metadata plus system bytes after flush and remount, relative to each method's own settled baseline.

| One additional synthetic worktree | Retained increment | Create + first status elapsed | Process CPU |
| --- | ---: | ---: | ---: |
| Stock Git | 2,625,536 B | 2.366 s | 0.057 s |
| Native snapshot and fresh index refresh | 561,152 B | 2.292 s | 0.067 s |
| Native snapshot and reflinked index | 593,920 B | 2.541 s | 0.058 s |

The reflink arm had a 32,768-byte higher retained increment than fresh refresh in this small repeat. The snapshot data delta was the same for both snapshot methods. The measurements apply to the synthetic control and separate fixture phases. [Reversed results and settled allocation](reversed.json)

Pass `--order indexclone-first --capacity` to reproduce this second run.
