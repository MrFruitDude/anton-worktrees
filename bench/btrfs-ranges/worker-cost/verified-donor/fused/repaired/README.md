# Size-changing edits with the original read order

A smaller fix keeps the fused verifier's initial line-ending scan. When a staged clone differs in size or content, the verifier finishes hashing the native Git object before restoring the path through Git. It removes rejected donors from the acceptance receipt and passes relative names to checkout. [Patch](resized.patch)

All four size-changing edits passed, including a committed blob larger than the donor limit. Missing, equal-length corrupt and wrong-length corrupt objects all prevented publication. All 6,001 files in each sealed seed and linked checkout matched the native Git oracle. A restored-mtime edit stayed isolated. The default two-second build also refused the same wrong-length corrupt object that the discarded preflight prototype accepted. [Default-build corruption receipt](corruption.json)

| Pair | Verifier | Warm wall | Warm CPU | Warm reads / writes | Total retained |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Original | 6.25 s | 1.54 s | 42.06 / 27.38 MB | 123.20 MB |
| 1 | Repaired | 7.02 s | 2.65 s | 42.06 / 28.00 MB | 123.92 MB |
| 2 | Repaired | 2.48 s | 1.30 s | 42.06 / 27.87 MB | 123.82 MB |
| 2 | Original | 3.52 s | 1.68 s | 42.06 / 27.87 MB | 123.92 MB |

Each guest accepted 3,313 donors covering 91.79 MB. Elapsed time and CPU changed direction between pairs. The result supports the compatibility fix. It gives no consistent speed or space advantage on the shared host. [Full measurements](results.json)

To reproduce, follow the [fused build steps](../README.md#reproduce). Apply this directory's patch to a second copy of that source. For matched coverage set `MAX_TIME` to 120 seconds in both copies, then build each with `cargo build --release --locked`. Run the parent harness with `--fused-binary` for the original and `--repaired-binary` for the fix. The published RC7 binary and checked donor inputs are also required. [Runner](../../run.py)
