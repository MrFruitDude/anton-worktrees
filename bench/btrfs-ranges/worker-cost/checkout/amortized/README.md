# T3 checkout speed and retained storage in the same lifecycle

Each arm retained twelve real T3 worktrees of the same four deterministic, incompressible 32 MiB assets on Btrfs. The two matched blocks reversed stock and released RC6. T3 .5452, Git, asset fixture and filesystem were the same. Each arm used a fresh private profile and the natural host cache. [Raw lifecycle and allocation records](results.json)

The stock arm used native Git. The RC6 arm installed Anton into a disposable HOME, registered the source, and issued a cold T3 checkout through the installed adapter. The cold miss had to publish its normal queue request. The runner invoked the ordinary bounded `maintain` command and verified that it consumed that request and published the seed. Each of the next eleven checkout RPCs had to record a seed hit and share a sampled physical extent with that seed. After a same-size edit with mtime restored, the runner drained bounded maintenance to idle and requested filesystem writeback. Maintenance ran outside create and first-status intervals. No donor was selected manually.

The installer wrote private unit files with a trial-only scheduler stub. The real maintenance command ran synchronously at normal process priority. These timings include worker execution but omit waiting for the periodic timer and do not emulate its low-priority execution. The installed service uses idle I/O priority and nice 15. Its timer includes a 15-minute inactivity interval. [RC6 installer source](https://github.com/MrFruitDude/anton-worktrees/blob/a483149a6e696d76bbc95dd9cfcd1e3b5a7850b9/src/install.rs#L84-L86)

The operational total includes profile startup and auth, private install and registration where applicable, every create plus first status, queue preparation, the edit and its first detection, final worker calls and filesystem writeback. Common fixture construction and test-only integrity checks are outside that total. The raw record also includes elapsed wall time through integrity verification. Filesystem writeback can include unrelated writes on the same mount.

Storage uses a strict FIEMAP interval union of all four tracked assets in the source, all twelve worktrees and every retained adapter seed payload. Every file needed a fully covered direct physical mapping, with no encoded, delayed, unknown or unwritten extents. Group totals can overlap and must not be added. The separate Git objects, Git metadata, T3 metadata and Anton state columns use inode-deduplicated allocated bytes. They exclude filesystem-wide allocation metadata and can count reflinked metadata extents more than once. Neither arm had a T3 checkout cache payload. The final measurement retains the edited worktree and all other trees.

## Results

**The combined target failed on this 12-worktree workload.** RC6 completed the create-and-first-status sequence sooner in both blocks. Counting setup, seed preparation, edit, maintenance and writeback made its operational lifecycle slower in both blocks. Retained tracked-data reduction was 6.50× in each block.

| Block | Arm | Cold create + status | Create + status, all 12 | Queue preparation | Final maintenance | Writeback | Operational lifecycle |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Stock | 0.99 s | 14.48 s | 0 | 0 | 0.10 s | 19.50 s |
| 1 | RC6 | 1.27 s | 9.24 s | 1.28 s | 1.67 s | 2.70 s | 23.27 s |
| 2 | RC6 | 0.78 s | 9.69 s | 1.25 s | 0.39 s | 0.32 s | 23.75 s |
| 2 | Stock | 1.17 s | 11.81 s | 0 | 0 | 0.27 s | 21.19 s |

The stock arms held 1,744,830,464 tracked data bytes. RC6 held 268,435,456 bytes before the edit and 268,439,552 after the edit and final maintenance, including the retained 128 MiB seed. Git object allocations were 134,279,168 bytes per arm. Other Git metadata was 552,960 bytes per arm. T3 metadata ranged from 3,162,112 to 3,190,784 bytes. RC6 state outside the tracked seed payload used 3,231,744 bytes per arm. Adding those allocation categories to tracked data gives about 4.60×, with the metadata accounting limits above.

All 48 creates verified branch, commit, first status and exact file manifest. Each RC6 profile verified eleven warm seed hits and sampled physical sharing. The queued worker accepted 128 MiB in each profile. In both profiles, twelve final bounded calls drained the queue to idle. Each retained edit was detected with the original mtime restored, and its source and eleven sibling worktrees kept their original data and clean Git status. The scratch profiles were removed after measurement.

## Reproduce

```sh
python3 -B bench/btrfs-ranges/worker-cost/checkout/amortized/run.py \
  --t3 "$T3_BINARY" --anton "$RC6_BINARY" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py) · [Earlier foreground-only checkout comparison](../README.md)
