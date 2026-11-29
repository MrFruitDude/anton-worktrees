# Optional V4 compressed archive index

Compressing the index alone reduced the measured archive from **88,266,513
to 85,380,055 bytes**. The saving is 2,886,458 bytes, or 3.27% of the whole
archive. The index fell from 3,543,514 to 657,048 bytes. A direct byte
comparison confirmed that the 84,722,975-byte dictionary and payload prefix
was unchanged. Both formats verified all 1,480 files against the source
inventory, including full-file SHA-256 and 1,024 sampled reads per format.

The same reader accepts existing V3 archives and the optional V4 format.
Normal packing still writes V3. The V4 converter accepts V3 and copies
its prefix unchanged. It changes only the index and trailer. The V4 index
is the existing JSON encoded as one checksummed Zstd frame. Both encoded
and decoded index lengths are capped at 32 MiB, with a bounded decoder
window. The reader rejects invalid trailers, length mismatches, extra
frame bytes and decode errors. Both versions share index validation.

| Linux warmed comparison | V3 p50 / p95 | V4 p50 / p95 |
| --- | ---: | ---: |
| Open and parse index, 144 opens per format | 12.06 / 13.34 ms | 14.98 / 17.39 ms |
| Read a sampled 4 KiB range, 3,072 reads per format | 27.49 / 63.45 µs | 27.25 / 62.05 µs |

Three batches alternated format order for both operations. The runner
opened each format before timing to warm its index and primed both file
ranges before timing reads. Both formats used the same JSON parser. Open
times exclude launching the process, and the range timers exclude index
loading. V4 traded about 2.92 ms of median warmed open time for the size
saving. Warm reads were close. One conversion took 3.84 s wall and 0.21 s
CPU on this host, including copying and flushing the unchanged prefix.
Full verify timings are retained in the raw data, where variable host
load prevents a wall-time comparison.

Linux and native Apple M1/APFS smoke tests rejected truncated trailers and
frames, oversized declared and encoded indexes, a frame exceeding its
declared size, trailing bytes and an invalid checksum. Concurrent writers
produced exactly one valid output. An existing file survived an attempted
overwrite, and invalid input produced no final file. The Mac build was an
offline portability smoke test on macOS 27.0.1 with Rust/Cargo 1.93.0.
The private scratch directory was removed. This patch adds no FUSE or
production reader support.

V3 SHA-256 is
`419168624b10e02220c74ae2b9e3a16ccd1b0590c1e04c6162aba5bab427e7f8`.
V4 SHA-256 is
`9c231fff34e1262822e4c81cde1bc14cb160389007d6a02b4c8f311decaf6351`.

## Reproduce

Run from this directory with a fresh disposable scratch directory, the
locked dependencies, Rust, Python 3.11 or newer, and `patch`. Set
`V3_ARCHIVE` to a readable V3 archive from the [portable study](../portable/README.md)
and `INVENTORY` to the corresponding local input manifest. The patch
applies to the adjacent portable crate. Its original files stay in place.

```sh
LAB="$PWD"
SCRATCH=$(mktemp -d)
mkdir "$SCRATCH/crate" "$SCRATCH/smoke"
cp -R "$LAB/../portable/Cargo.toml" "$LAB/../portable/Cargo.lock" \
  "$LAB/../portable/src" "$SCRATCH/crate/"
patch -p1 -d "$SCRATCH/crate" < "$LAB/compact-index.patch"
export CARGO_TARGET_DIR="$SCRATCH/target"
cargo build --manifest-path "$SCRATCH/crate/Cargo.toml" --release --locked --offline
TOOL="$CARGO_TARGET_DIR/release/anton-chunk-study"
(
  cd "$SCRATCH/smoke"
  python3 -B "$LAB/smoke.py" "$TOOL" > "$SCRATCH/smoke.json"
)
"$TOOL" compact-index "$V3_ARCHIVE" "$SCRATCH/converted.v4"
python3 -B "$LAB/verify-full.py" --binary "$TOOL" --v3 "$V3_ARCHIVE" \
  --v4 "$SCRATCH/converted.v4" --inventory "$INVENTORY" --output "$SCRATCH/full.json"
python3 -B "$LAB/compare.py" --binary "$TOOL" --v3 "$V3_ARCHIVE" \
  --v4 "$SCRATCH/converted.v4" --scratch "$SCRATCH" --output "$SCRATCH/costs.json"
```

For the measured Linux system zstd configuration, set
`ZSTD_SYS_USE_PKG_CONFIG=1` before building. On macOS, use the locked bundled
library and the native Rust toolchain.

[Full verification](full.json) · [Repeated measurements](costs-linux.json) ·
[Linux smoke](smoke-linux.json) · [macOS smoke](mac-smoke.json)
