# Rust base-metadata capture buffering

The 8 KiB and 256 KiB capture builds read the same pinned, actual Cargo corpus and archive in two counterbalanced pairs. Each capture verified 1,480 regular artifacts and emitted 56 directory rows. The runner measured process wall time and used `wait4` for process-only CPU. It read the exited child's final Linux `/proc/PID/io` counters before reaping it. `syscr` counts read-family calls across the entire capture command. `rchar` counts bytes passed through those calls, including cached data. `read_bytes` counts storage reads charged to the process.

Timing covers command launch, capture and exit. Independent sidecar verification runs after all samples and is outside timing. All four sidecars were compared byte for byte with a sidecar independently emitted from the real file and directory permission bits, nanosecond mtimes and caller ownership. Each output file had mode `0600`. The archive and inventory digests were rechecked after the experiment.

The host's caches were left in their normal state. Use the raw per-round observations when interpreting the timings. The counterbalanced order limits order effects over two pairs while leaving host load and cache residency uncontrolled.

## Full-corpus result

| Median across two captures per build | 8 KiB | 256 KiB |
| --- | ---: | ---: |
| Read-family calls | 337,070 | 20,801 |
| Bytes returned by read-family calls | 2,743,233,193 | 2,743,233,169 |
| Storage read bytes charged to the process | 0 | 0 |
| Process CPU | 12.128 s | 11.949 s |
| System CPU | 0.444 s | 0.368 s |
| Wall time | 13.031 s | 12.281 s |

The larger buffer removed 316,269 read-family calls per capture in both rounds, a 93.8% reduction. Process CPU was lower by 0.239 s and 0.118 s in the two paired samples. Wall time was 1.597 s faster in the first pair and 0.097 s slower in the second. Two samples per build do not establish a repeatable latency gain.

Each capture emitted the same 15,448 bytes, with SHA-256 `414ba520fc022d72d877d8353c5879e1051e622261c19b82510ebcfe24cf34b5` for the independently verified sidecar.

## Reproduce

Supply the captured 8 KiB baseline binary and a separately built 256 KiB candidate. Each binary must support `capture-base-metadata`. The runner needs Linux, access to the 12 real Cargo output roots in the private inventory, the matching archive, and disposable scratch storage.

```sh
python3 -B verify.py --archive "$ARCHIVE" --inventory "$INVENTORY" \
  --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --scratch "$SCRATCH" --output "$OUTPUT"
```

[Raw observations](result.json) · [Runner](verify.py)
