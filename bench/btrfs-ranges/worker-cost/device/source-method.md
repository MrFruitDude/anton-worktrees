# Public T3 source on isolated Btrfs devices

Four reversed pairs compared RC5 and the candidate in eight fresh, networkless, two-vCPU KVM guests. Each guest got a newly formatted Btrfs device and extracted the same checksum-verified public T3 archive. The main checkout matched Git tree `b9fd7825cf27b09c946322d8f54d52884813154b` and contained 6,001 tracked files totaling 114,354,961 bytes. Native Git created one detached linked checkout with independent storage. The runner appended the same edits as the host source test, staged the first, left the second unstaged, and created an untracked file. [Runner](source.py) · [Raw results](source-results.json)

Setup and counter controls finished before timing. The runner measured each native `maintain` command through idle at nice level 15 and idle I/O priority. It recorded subprocess wall time and child CPU, then measured the additional time through `syncfs` before sampling the guest Btrfs device. A 1 MiB write and uncached read validated the device counters for every guest. The guest volumes and workloads were isolated on a shared host.

| Metric | RC5 median | Candidate median | Pairs lower with candidate |
| --- | ---: | ---: | ---: |
| Maintenance command wall time | 1,073.9 ms | 993.9 ms | 3 of 4 |
| Wall time through flush | 1,189.5 ms | 1,079.2 ms | 3 of 4 |
| Child CPU | 647.4 ms | 538.6 ms | 3 of 4 |
| Virtual device write bytes | 23,621,632 | 23,556,096 | 2 of 4 |
| Virtual device read bytes | 0 | 0 | 0 of 4 |

The command wall-time changes for the four pairs were 1,487.7 ms faster, 35.4 ms slower, 9.5 ms faster, and 283.8 ms faster. The large wall-time regression observed on the direct shared-host run did not reproduce in these guests. The four pairs provide limited evidence about elapsed time on other hosts.

All sweeps produced the same four reports and accepted 114,348,809 logical bytes per guest. Source and linked checkout file bytes and modes matched after maintenance. The staged index, mixed Git status, and untracked file were preserved. Counter controls reported reads in every guest. Maintenance itself recorded zero device reads after setup.

## Downloaded RC5 and RC6 packages

The same four reversed pairs were rerun using the released x86-64 glibc executables. The archive and checksum sidecar matched GitHub's asset digests for both tags. Each binary matched its verified archive member and reported the tagged version. All maintenance reports, checkout hashes, staged indexes, Git statuses, and device controls matched the expected observations. [Packaged-run raw data and asset identities](released-source.json)

| Metric | RC5 median | RC6 median | Pairs lower with RC6 |
| --- | ---: | ---: | ---: |
| Maintenance command wall time | 1,168.9 ms | 907.2 ms | 3 of 4 |
| Wall time through flush | 1,285.6 ms | 1,008.3 ms | 3 of 4 |
| Child CPU | 684.8 ms | 547.8 ms | 4 of 4 |
| Virtual device write bytes | 23,539,712 | 23,343,104 | 2 of 4 |
| Virtual device read bytes | 0 | 0 | 0 of 4 |

```sh
TMPDIR="$SCRATCH" python3 -B bench/btrfs-ranges/worker-cost/device/source.py \
  --archive "$T3_SOURCE_TGZ" --qemu "$QEMU" --bios-dir "$BIOS_DIR" \
  --kernel "$GUEST_KERNEL" --rc5 "$RC5" --candidate "$CANDIDATE" \
  --parent "$SCRATCH" --output "$OUTPUT"
```
