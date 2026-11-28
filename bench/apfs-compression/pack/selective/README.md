# Encode only the largest APFS pack savings

The selective parallel arm retained about **7.4 MB less** and read **23.4 MB less** than built-in T3 in both pairs. Stage CPU still rose **16–20%**, stage elapsed time was higher in both pairs, and first-create latency moved in opposite directions. This trial did not meet the preparation and first-create target.

This fixture experiment keeps the native Git checkout for most files and reuses the packed Git zlib stream for selected TypeScript files. The comparison uses built-in T3 and two versions of the same Rust selection. The serial arm completes the encoded subset first. The parallel arm runs native Git on its disjoint subset while Rust validates and installs the selected files.

The dry survey observed a 4,096-byte APFS block size. The estimate rounds ordinary file length up to a full block. It charges inline compression one block and resource-fork compression the rounded fork length plus one block for metadata. At least three estimated saved blocks selected 319 paths, against 546 at two blocks. The higher threshold kept 1,610 of 2,348 estimated saved blocks (69%) while selecting 23% of the 1,385 eligible paths. The sample included 79 inline streams and 240 resource forks, and Git received the remaining 1,298 paths. [Dry survey](survey.json)

Both Rust arms retain the earlier full pack and index verification, per-stream CRC and Git object hash, complete zlib consumption, native output flags and modes, and transparent content readback. Preparation lists the pinned Git index and creates the selected parents before starting the two disjoint writers. The stage waits for native completion and clears its private files and index before returning failure. A native Rust test exercises a simulated error in either branch. A separate APFS smoke rejects corruption in a pack record reserved for normal Git and verifies all 1,615 TypeScript files. All 319 encoded files recorded a per-file saving of at least three APFS blocks, totaling 1,850 blocks by `st_blocks`. That per-file counter excludes metadata charged elsewhere on the volume. Larger-than-one-chunk files and deltas stay in Git. [Smoke observations](smoke.json) · [Earlier full pack experiment](../t3/README.md) · [Earlier mapped pack experiment](../cost/README.md)

## Timed comparison

One MacBook, macOS 27.2.1, official arm64 T3 .5399 and six fresh APFS images. The two blocks reverse the three arms. Each profile includes one cold create and three cache hits. Warm RPC is the median of the three hits. The virtual-device totals include verification and the recorded preparation. Retained allocation subtracts the empty filesystem. The one-minute host load average was 8.0–9.9 on 14 logical CPUs. Raw results retain the one-, five- and fifteen-minute samples for each profile. [Measurements and exact hashes](measured.json)

| Block | Arm | Stage CPU s | Stage elapsed s | First RPC ms | Warm RPC ms | Device read MB | Device write MB | Retained MB |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | Built-in | 0.334 | 0.295 | 511.6 | 183.1 | 157.84 | 88.24 | 125.22 |
| 1 | Selective serial | 0.374 | 0.550 | 657.0 | 181.8 | 134.45 | 80.98 | 117.73 |
| 1 | Selective parallel | 0.402 | 0.325 | 483.8 | 170.1 | 134.44 | 81.82 | 117.82 |
| 2 | Selective parallel | 0.391 | 0.330 | 533.6 | 174.0 | 134.46 | 81.81 | 117.80 |
| 2 | Selective serial | 0.357 | 0.340 | 412.8 | 189.0 | 134.41 | 80.95 | 117.73 |
| 2 | Built-in | 0.336 | 0.264 | 385.5 | 170.4 | 157.81 | 88.27 | 125.16 |

Parallel work with the same selected files shortened stage elapsed time by 225 ms and 10 ms against serial. It added 28 and 34 ms of stage CPU. It took 30 and 66 ms longer to prepare than built-in and saved 6.4 MB of virtual writes per profile. The two reversed blocks and variable latency limit inference beyond this fixture.

All 24 checkouts matched bytes and modes and had clean Git status. All 18 warm cache hits matched the cache's APFS clone identifier on an uncompressed control. In both selective arms, Git detected the same-size, restored-mtime edit to a type-4 file in each cold/warm pair. The mounted source, private cache and untouched peers kept their bytes.

## Reproduce

Run from a disposable checkout of this repository on arm64 macOS with Homebrew Git and Python, Rust, the public 1,615-file T3 fixture and the unpacked official T3 .5399 binary. [Fixture preparation](../../README.md)

```sh
proof=bench/apfs-compression/pack/selective
baseline=bench/apfs-compression/pack/t3
scratch=$(mktemp -d)
cp "$baseline/materialize.rs" "$baseline/resource_fork.rs" "$scratch/"
patch "$scratch/materialize.rs" < "$proof/materialize.patch"
manifest="$PWD/$proof/source.sha256"
(cd "$scratch" && shasum -a 256 -c "$manifest")
git apply "$proof/harness.patch"
rustc --edition 2021 -D warnings --test "$scratch/materialize.rs" -o "$scratch/cleanup-test"
"$scratch/cleanup-test"
binary=bench/apfs-compression/pack-selective
rustc --edition 2021 -D warnings -O "$scratch/materialize.rs" -o "$binary"
PYTHONPATH=bench/apfs-compression python3 "$proof/survey.py" "$PUBLIC_FIXTURE" "$binary"
PYTHONPATH=bench/apfs-compression python3 "$proof/smoke.py" "$PUBLIC_FIXTURE" "$binary"
python3 bench/apfs-compression/t3_compression.py --fixture "$PUBLIC_FIXTURE" \
  --t3 "$T3_BINARY" --output "$OUTPUT" --measure-io
```
