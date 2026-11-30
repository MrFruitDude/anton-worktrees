# Checking a cloned seed against Git's blob stream

On the 6,001-file public T3 tree, comparing the private Btrfs clone to the bytes emitted by Git saved 0.55 to 0.73 seconds during seed preparation across two reversed pairs. Both versions verified 3,313 donors covering 91,789,962 bytes. Both read 42.06 MB from the guest volume during preparation. [Raw results](results.json)

| Pair | Verifier | Warm wall | Warm CPU | Through checkout, status and flush | Total retained |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Checked | 3.31 s | 2.39 s | 6.03 s | 123.92 MB |
| 1 | Fused | 2.57 s | 1.60 s | 5.03 s | 123.95 MB |
| 2 | Fused | 2.15 s | 1.37 s | 4.71 s | 123.92 MB |
| 2 | Checked | 2.70 s | 1.73 s | 5.17 s | 124.21 MB |

The checked version hashes the clone and the native object separately. The fused version hashes the native Git blob and compares the clone byte for byte against that stream. It still reads the clone first to check line-ending rules. The experiment used fresh two-vCPU Linux guests with Btrfs compression. Total retained includes the source repository, private seed, linked checkout and filesystem metadata. The source, stage entries, sealed seed and linked checkout passed the native oracle, strict fsck and edit isolation checks. The first pair also checked dirty same-length donors and rejected missing and corrupted Git objects.

An earlier comparison used the same executable in both arms. The table uses only the corrected run. Each guest recorded its executed binary's SHA-256, which matched the expected arm in all four runs. The fused build used an extra stderr diagnostic on failed warming. Timings cover successful builds.

## Reproduce

Start with the [checked donor build](../README.md#checked-variant) and preserve a copy of its binary. Apply [fused.patch](fused.patch) on top, then rebuild in release mode. Use the parent runner with the same public bundle, GNU RC7 binary, QEMU, firmware and kernel as the checked experiment. Pass the checked executable as `--binary` and the new executable as `--fused-binary`. Use a fresh `--output` path. The default comparison runs both orders. [Runner](../run.py)

A [follow-up on size-changing edits](stream/README.md) compares the revised verifier under the normal time budget and at equal coverage.

The [smaller size mismatch fix](repaired/README.md) kept the original read order and passed the same edits. Its speed changed direction across the matched pairs.
