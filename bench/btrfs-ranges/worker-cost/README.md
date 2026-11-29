# CPU cost of Linux worktree maintenance

Anton RC6 lowers the CPU cost of finding and sharing equal bytes in existing Btrfs worktrees. The worker first asks whether the destination has any shared extents. A wholly private destination goes straight to the kernel’s existing equality check. The worker also formats file identity records only for partial jobs and prepares one SQLite completion statement per batch. The database format and byte-comparison ioctl are the same as in RC5.

![Child CPU per maintenance sweep for RC5 and the candidate](worker-cpu.png)

## Public T3 source

Four matched pairs in fresh KVM guests ran a full sweep over an ordinary Git checkout of 6,001 public T3 files and a linked checkout with staged, unstaged and untracked changes. Both builds submitted and shared the same 114,348,809 bytes. Both kept the expected bytes, file modes, staged index and working status. The guest counters include filesystem metadata. [Device method and raw measurements](device/source-method.md)

| Median per sweep | RC5 | Candidate |
| --- | ---: | ---: |
| Child CPU | 647 ms | 539 ms |
| Elapsed | 1,074 ms | 994 ms |
| Elapsed through filesystem flush | 1,189 ms | 1,079 ms |
| Guest device writes | 23.62 MB | 23.56 MB |
| Guest device reads after setup | 0 | 0 |

Elapsed time on the shared Linux host was sensitive to trial order and other activity. With RC5 first in the initial pair, the four-pair medians were 1.82 s for RC5 and 6.99 s for the candidate. A new four-pair series starting with the candidate measured 3.30 s and 1.16 s respectively. CPU fell in both series, from 766 to 507 ms and from 613 to 484 ms. The host measurements support a CPU reduction. Elapsed speedups will depend on the workload. Each run verified 6,001 files in both trees. [First series](source.json) · [Reversed series](host-reverse.json)

## Private and already shared files

On 1,024 ordinary files of 8 KiB each, eight host pairs per layout yielded median CPU of 145 to 116 ms for independent copies and 88 to 76 ms for existing reflinks. Separate syscall traces on 64 independent files recorded 128 extent queries with RC5 and 64 with the candidate. Each still issued 64 kernel deduplication calls. Both builds used 128 extent queries and zero deduplication calls on the 64 previously shared files. [Paired runs](paired.json) · [Kernel calls](ioctls.json)

Two additional matched guest pairs per layout preserved identical maintenance reports, dirty edits and checksums. Device writes differed by at most 32 KiB per pair. Median CPU fell from 147 to 113 ms on independent copies and from 106 to 87 ms on reflinked copies. The guest runs used the production worker with normal Linux idle I/O priority. [Device controls](device/README.md)

## Packaged T3 thread opens

Four isolated Linux T3 profiles completed all 96 warm browser opens while the two workers shared the same data in the background. Median thread-open time fell from 152 to 95 ms in the first pair and from 103 to 97 ms in the reversed pair. Two paired profiles per route provide limited precision for the UI result. [Actual click overlap, worker CPU and raw timings](ui/README.md) · [Public package checks](packages.md)

## Reproduction

Use RC5 and RC6 release binaries, a disposable Btrfs scratch directory and the [pinned public fixture builder](../../results/checkout-macos-rc2/harness/build_t3_fixture.py). The original comparisons used source builds with identical package versions. Their executable hashes are recorded in each dataset. Run the following from the repository root.

```sh
python3 bench/btrfs-ranges/worker-cost/source.py --baseline "$RC5" --candidate "$RC6" \
  --archive "$T3_SOURCE_TGZ" --scratch "$SCRATCH" --output "$SCRATCH/source.json"
python3 bench/root_identity.py "$RC5" "$RC6" --pairs 8 --files 1024 \
  --scratch "$SCRATCH" --output "$SCRATCH/pairs.json"
python3 bench/btrfs-ranges/worker-cost/ioctls.py --baseline "$RC5" --candidate "$RC6" \
  --strace "$STRACE" --scratch "$SCRATCH" --output "$SCRATCH/ioctls.json"
```
