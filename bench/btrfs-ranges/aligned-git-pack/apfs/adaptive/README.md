# Adaptive APFS prefix screen

Trying 4, 8, 12 and 16 KiB compressed prefixes per 64 KiB stripe admitted **zero additional blobs** in the pinned public T3 corpus. The fixed and adaptive plans accepted the same 224 of 230 regular blobs of at least 64 KiB. All 224 accepted plans had identical pack SHA-1s. [Per-blob fit, timings and pack IDs](screen.json)

The seven large binaries gave the same result under both policies. Ghostty WASM still fit at 4 KiB. The five GLBs failed at the same stripe as before. The WOFF2 font got through its first stripe with a wider prefix and failed at the next one. The six declined blobs total 13,254,640 source bytes. Their six independent default-compression Git packs total 8,363,233 bytes. The screen generated no candidate pack files for the declines.

Planning elapsed time was 185.5 ms for fixed and 185.9 ms for adaptive, summed across the 230 blobs in one host pass. The adaptive sum includes 36.3 ms planning declines. End-to-end screening took 2.03 s including bundle validation, Git extraction, planning and the singleton pack controls. The earlier native fixed-prefix measurements still describe the accepted layouts. [Native APFS trials](../README.md)

## Reproduce

Run on the pinned public source bundle from the earlier APFS experiment. The screen computes both layouts in memory and stages newly eligible assets only when the 16 KiB CoW estimate plus an index page beats an ordinary singleton pack.

```sh
python3 run.py --bundle "$BUNDLE" --assets "$SCRATCH/eligible" \
  --output "$SCRATCH/adaptive-screen.json"
```
