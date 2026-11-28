# Private APFS pack snapshot trial

Keep the current packed writer. Mapping a private APFS clone shortened stage wall time in both blocks, but stage CPU moved in opposite directions and virtual-device traffic increased in both. The candidate remained more CPU-intensive than built-in T3.

The earlier [native Git timestamp comparison](../../../apfs-native-index/README.md) finished with [per-file](../../../apfs-native-index/per-file/timestamp-boundary.json) and [bulk](../../../apfs-native-index/bulk/timestamp-boundary.json) data. All 12 tested worktrees detected all nine restored-mtime edits under default Git settings. With the later reduced Git stat checks, the per-file method detected 2/9 and 5/9 in the first two phases, versus 9/9 for stock. The bulk method produced one of three candidate canary hits.

## Method

The candidate APFS-clones the source pack into the private staging directory, opens it read-only and unlinks the temporary name. It maps the immutable copy and borrows compressed ranges through materialization. The current writer reads the whole pack into heap storage and copies each admitted payload to another buffer. Both hash the entire pack once per preparation and retain index hash, offset, CRC, complete zlib, Git blob identity and output verification. Selected-entry checks alone do not cover pack bytes used by native fallback. The fault probe flipped a byte in a blob reserved for Git and verified checksum rejection before any checkout file was created.

Two reversed blocks used six fresh APFS images on an arm64 MacBook with macOS 27.2.1 and the authenticated official T3 nightly 20261128.5399 binary. Each profile ran one miss and three cache hits for 1,615 TypeScript files, a symlink and a regular control file. Both packed arms reused 1,033 inline and 352 resource-fork streams and used regular Git for 232 paths. The candidate mapped 7,970,804 pack bytes per profile. CPU and wall columns cover the entire private prepare stage. Warm RPC and second Git status are medians of three checkouts per profile. Virtual-device I/O covers the miss and three warm checkouts, including the stage. Retained MB is the change from empty APFS after the source, caches and all worktrees were written.

| Block | Arm | Stage CPU s | Stage wall s | Miss RPC ms | Warm RPC ms | Warm Git status ms | Reads MB | Writes MB | Retained MB |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Built-in | 0.334 | 0.490 | 414.2 | 179.4 | 16.51 | 157.77 | 89.35 | 125.68 |
| 1 | Current packed | 0.426 | 0.491 | 468.6 | 168.9 | 15.72 | 116.17 | 76.31 | 114.72 |
| 1 | Mapped snapshot | 0.436 | 0.443 | 597.0 | 163.4 | 15.02 | 124.12 | 77.23 | 114.69 |
| 2 | Mapped snapshot | 0.425 | 0.420 | 468.4 | 171.0 | 17.81 | 116.87 | 76.87 | 114.70 |
| 2 | Current packed | 0.511 | 1.324 | 1084.0 | 233.8 | 18.17 | 116.16 | 76.32 | 114.75 |
| 2 | Built-in | 0.330 | 0.301 | 591.7 | 166.9 | 16.45 | 157.80 | 89.21 | 125.14 |

Stage CPU moved +2.3% and −17.0% from current packed to the candidate. The long block 2 current-packed wall time makes the size of the apparent latency benefit uncertain. Candidate traffic rose by 7.95/0.70 MB reads and 0.92/0.56 MB writes against current packed. The packed arms retained about 10–11 MB less than built-in T3. These counters describe one virtual-disk workload. Physical SSD traffic and peak memory were unmeasured.

All 24 checkouts matched the same full content checksum and had clean Git status. Mode observations matched across root, directories, regular files, symlink and control. The control's APFS clone ID confirmed all 18 warm cache hits independently of compression flags. In each profile, the post-timing cold and warm edits retained size and restored mtime, produced the same modified Git status, and left the mounted source, cache and sibling worktrees unchanged. Both packed arms verified a type-4 compressed warm file before its edit. [Sanitized observations](measured.json) and [fault smoke](smoke.py).

## Reproduce

Use a disposable repository on arm64 macOS with Homebrew Git and Python, Rust, the verified .5399 release and the public fixture from [the packed T3 study](../t3/README.md). Run from the repository root. The harness patch applies directly to the shared benchmark. The writer patch applies to a scratch copy of the published Rust baseline. The materializer and resource-fork source hashes cover both arms.

```sh
proof=bench/apfs-compression/pack/cost
current=bench/apfs-compression/pack/t3
scratch=$(mktemp -d)
mkdir "$scratch/current" "$scratch/candidate"
for arm in current candidate; do
  cp "$current/materialize.rs" "$current/resource_fork.rs" "$scratch/$arm/"
done
patch "$scratch/candidate/materialize.rs" < "$proof/materialize.patch"
manifest="$PWD/$proof/source.sha256"
(cd "$scratch" && shasum -a 256 -c "$manifest")
git apply "$proof/harness.patch"
rustc --edition 2021 -O "$scratch/current/materialize.rs" -o bench/apfs-compression/pack-materializer
rustc --edition 2021 -O "$scratch/candidate/materialize.rs" -o bench/apfs-compression/pack-cost
PYTHONPATH=bench/apfs-compression python3 "$proof/smoke.py" "$PUBLIC_FIXTURE" \
  bench/apfs-compression/pack-cost resource
python3 bench/apfs-compression/t3_compression.py --fixture "$PUBLIC_FIXTURE" \
  --t3 "$T3_BINARY" --output "$OUTPUT" --measure-io
```
