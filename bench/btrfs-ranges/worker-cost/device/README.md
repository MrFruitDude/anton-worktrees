# Native Btrfs worker device I/O

Two reversed pairs per starting layout compared source-built RC5 and the candidate. Each arm booted a fresh networkless two-vCPU KVM guest with a dedicated Btrfs `vdb`. The fixture contained a 24 MiB source checkout and three native Git worktrees. The independent layout kept ordinary Git allocations. The reflinked layout ran `FICLONE` on each matching file. Both layouts then received one isolated same-size edit per worktree. FIEMAP verified the initial layout and the final shared extent for one unchanged file. The runner verified every file checksum and each worktree's expected dirty status after maintenance. [Runner](run.py) · [Raw counts, reports, and executable hashes](results.json)

Each sweep ran the native `maintain` command with nice level 15 and idle I/O priority. It measured the subprocess wall time and child CPU, then flushed Btrfs with `syncfs` before reading `/sys/block/vdb/stat`. Each trial's positive control registered at least 1 MiB of device reads and writes. The workload used the natural cache state after setup. Device counts include filesystem metadata on the guest virtual disk.

| Starting layout | RC5 read bytes | Candidate read bytes | RC5 median write bytes | Candidate median write bytes | Child CPU median, RC5 → candidate |
| --- | ---: | ---: | ---: | ---: | ---: |
| Independent | 0 | 0 | 5,160,960 | 5,177,344 | 147.316 → 112.974 ms |
| Reflinked | 0 | 0 | 3,768,320 | 3,751,936 | 106.064 → 87.133 ms |

All four pairs had identical native reports pass by pass. Each reached idle in three passes. In independent trials the kernel accepted 75,300,864 logical bytes. In reflinked trials the worker skipped 75,300,864 mapped-shared bytes and the kernel accepted zero bytes. Paired device-write changes were at most 32 KiB. Child CPU fell in every pair. Wall time varied substantially across trials. The sample measures guest virtual I/O and CPU for this workload.

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/worker-cost/device/run.py \
  --qemu "$QEMU" --bios-dir "$BIOS_DIR" --kernel "$GUEST_KERNEL" \
  --rc5 "$RC5" --candidate "$CANDIDATE" --parent "$SCRATCH" --output "$OUTPUT"
```
