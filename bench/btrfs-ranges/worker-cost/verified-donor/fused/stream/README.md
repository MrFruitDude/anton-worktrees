# Verify a seed clone in one read

A local edit that changes file length made the earlier fused verifier abandon seed preparation. The revised verifier restores that path through Git and preserves the edit in the original checkout. In two reversed Btrfs pairs it also finished preparing the full T3 seed faster. Only one pair accepted the same donor bytes in both arms. [Two-second trials](results.json)

| Pair | Verifier | Donor bytes accepted | Warm wall / CPU | Warm device reads / writes | Total retained |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Fused | 74.12 MB | 3.34 / 1.43 s | 36.78 / 33.44 MB | 129.59 MB |
| 1 | Single read | 91.79 MB | 2.43 / 1.18 s | 42.06 / 28.13 MB | 124.12 MB |
| 2 | Single read | 91.79 MB | 3.10 / 1.46 s | 42.06 / 27.80 MB | 123.85 MB |
| 2 | Fused | 91.79 MB | 3.61 / 1.56 s | 42.06 / 27.61 MB | 123.72 MB |

The two-second budget limits when a clone can start. The revised version saves eligible private clones first. It then compares each clone with Git's decoded bytes, checks line endings, and hashes the framed native object in the same pass. A mismatch returns the path to native Git checkout. It rejects the seed if any proposed donor's native object is missing, has the wrong type or hash, or would push the total decoded stream above 128 MiB. Each of the four seeds and linked checkouts matched all 6,001 files. Strict fsck and restored-mtime edit isolation passed. The native-required Rust suite also passed all 35 tests on the two-second candidate on Btrfs. The work ran on a shared Linux host. [Patch](stream.patch)

## Dirty files and damaged objects

Four edits grew or truncated committed files. Two original blobs lay outside the donor size range, and one path contained a space. The revised verifier rebuilt all four original files in the seed and preserved the dirty source bytes and stage entries. The earlier verifier declined to warm this repository.

During development a size-only preflight published a damaged 14,348-byte blob in place of the committed 14,336-byte file. The final verifier hashes the native data even when the donor length differs. The exact fixture then produced no seed. The guest controls additionally rejected missing, equal-length corrupt and different-length corrupt blobs. These tests cover the proposed donor path in a private SHA-1 fixture. Concurrent Git object-store mutation is unqualified. [Before and after receipts](corruption.json)

## Equal coverage

For this diagnostic only, both builds allowed clone attempts for 120 seconds. Both processed the same 3,329 candidates and accepted the same 3,313 files, totaling 91,789,962 bytes. Each guest verified its binary's digest. The ordinary two-second runs above measure the configured behavior.

| Pair | Verifier | Warm wall / CPU | Through checkout, status and flush | Warm reads / writes | Total retained |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | Fused | 3.07 / 1.56 s | 7.57 s | 42.06 / 27.51 MB | 123.85 MB |
| 1 | Single read | 6.43 / 1.76 s | 15.01 s | 42.06 / 28.13 MB | 124.24 MB |
| 2 | Single read | 5.50 / 1.51 s | 11.03 s | 42.06 / 28.62 MB | 123.98 MB |
| 2 | Fused | 2.23 / 1.28 s | 4.72 s | 42.06 / 27.97 MB | 124.11 MB |

At equal coverage the revised verifier took longer in both pairs and used more CPU. Warm reads were equal and writes increased slightly. These measurements support the dirty-file fix, but do not establish a performance improvement.

[Chart](matched.png) · [Raw trials](matched.json)

## Reproduce

Build the [original fused verifier](../README.md#reproduce), preserve its binary, then apply this directory's patch and rebuild in release mode. Pass the new executable to the parent runner with `--stream-binary`, retaining the checked and fused executables and other arguments from the original comparison. [Runner](../../run.py)

For the equal-coverage comparison, change only `MAX_TIME` in `src/seed/verified_donor.rs` from 2 to 120 seconds in both builds and rerun with a fresh output path. The chart reads `matched.json`. [Chart source](plot.py)
