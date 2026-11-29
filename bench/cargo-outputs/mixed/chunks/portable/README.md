# Portable one-hop Cargo artifact archive

The portable Linux build reproduced the measured reference at **88,266,513
bytes**, with SHA-256
`419168624b10e02220c74ae2b9e3a16ccd1b0590c1e04c6162aba5bab427e7f8`.
The full Linux run verified all 1,480 files and 1,024 sampled reads. The
4 KiB gear target, level 12, 114,688-byte training dictionary and one-hop
references were unchanged. The exact-file fast path reused 1,065 recipes
after comparing every source byte to its recorded chunks. The dictionary
digest and 32,034 delta references also matched the reference.

| Full Linux workload | Wall | CPU |
| --- | ---: | ---: |
| Pack, including training and flush | 175.21 s | 127.10 s |
| Verify, including sampled reads | 26.10 s | 18.23 s |

Wall time was higher than the prior run while CPU time was lower. These
were sequential runs on a shared host. The portable pack retained
446,000,876 unique plaintext bytes and the process high-water RSS reported
by the measuring harness was 499,344 KiB. The runner caps unique plaintext
at 512 MiB and separately limits input, index, files, chunk counts, recipe
references and donor anchors. The named caps limit that data, with process
memory also including codec and index overhead.

The native Apple M1/APFS and Linux small fixtures each verified 11 files and
1,024 reads per mode. All three modes emitted byte-identical archives across
the platforms. Each mode also matched native direct reads, including ranges
crossing fixed chunk boundaries. The checks rejected nonexistent inputs,
zero-file inventories, mismatches, corruption, forward references, invalid
ranges, and oversized input or index structures. Noclobber preserved a prior
archive, and source bytes, modes, modification times and inodes stayed intact.
Both hosts rejected an archive above the aggregate recipe-reference cap.
Zero-byte items were accepted and directly readable with a zero-length range.

macOS ran an offline release build using a private staged registry. A separate
small 218,882-byte gear pack took 0.03 s wall and 0.01 s CPU, and verification
took 0.02 s wall and 0.01 s CPU at the host timer's resolution. The Mac run is
a portability smoke test. It did not run the full corpus or measure a
cross-platform performance comparison. Linux retains its advised-cold
sampling; macOS reports that field as null.

The tested Linux host was x86_64 Linux 7.2.15 with Rust/Cargo 1.99.1 and
system zstd 1.5.7. The native host was Apple M1 macOS 27.0.1 (26A434) with
Rust/Cargo 1.93.0 and the locked bundled zstd 1.5.7. Both compiled source files
match SHA-256 `1199a9c3b2f6ecfad98901574980f53e74283417783fbcb15c318a77b4fbf92c`.
The private Mac scratch directory was removed and its absence verified.

## Build and run

Run these commands from this directory with Rust, Python 3.11 or newer, and
Git installed. Use a fresh disposable scratch directory. Offline builds
require the lock file's dependencies to be present in the selected Cargo
home. Use `cargo fetch --locked` during setup if needed. The measured Linux
build used pkg-config and the system libzstd.

```sh
LAB="$PWD"
SCRATCH=$(mktemp -d)
export CARGO_TARGET_DIR="$SCRATCH/target"
mkdir -p "$SCRATCH/tmp" "$SCRATCH/smoke"
export TMPDIR="$SCRATCH/tmp"
# Linux with libzstd 1.5.7 installed. Omit this variable on macOS to use
# the locked bundled zstd as in the native Mac build.
export ZSTD_SYS_USE_PKG_CONFIG=1
cargo build --manifest-path "$LAB/Cargo.toml" --release --locked --offline
TOOL="$CARGO_TARGET_DIR/release/anton-chunk-study"
(
  cd "$SCRATCH/smoke"
  python3 -B "$LAB/smoke.py" "$TOOL"
  python3 -B "$LAB/bounds.py" "$TOOL" > bounds.json
)
python3 -B "$LAB/verify-results.py"
```

The smoke harness creates two linked Git worktrees and their input files.
Its outputs remain under `$SCRATCH/smoke`. The last command checks the
recorded evidence, including the original winning archive digest and small
cross-platform parity.

To build on an Apple Silicon Mac with an isolated offline cache, stream
`python3 -B stage-cargo.py "$REGISTRY_HOME"` into `tar -xf -` in the
private Mac build directory, where the frozen project files are staged.
Set `CARGO_HOME="$PWD/private-cargo-home"`, use the matching installed
native Rust toolchain, and build with
`cargo build --release --locked --offline --target aarch64-apple-darwin`.
The native binary is under the Cargo target directory at
`aarch64-apple-darwin/release/anton-chunk-study`. Use the same smoke and
bounds commands with that binary.

## Run on a local Cargo inventory

Generate an inventory for a readable worktree family using the parent
[Cargo artifact inventory script](../../inventory.py), or supply another
manifest of local roots, relative files, byte counts and SHA-256 values.
The published inventory record removes the original paths and cannot be
passed directly to the runner. A different corpus will yield different
measurements. The Linux sweep trains a 114,688-byte dictionary and needs
enough distinct input samples. Use the small fixture or pass a smaller
dictionary size to the direct pack command for a small corpus.

```sh
python3 -B "$LAB/../../inventory.py" --repo "$REPO" --output "$SCRATCH/inventory.json"
python3 -B "$LAB/measure.py" --tool "$TOOL" \
  --inventory "$SCRATCH/inventory.json" --scratch "$SCRATCH" \
  --output "$SCRATCH/measurement.json" --cases gear4-12-dict-delta
```

Pass `--expect-reference-corpus` only when replaying the original manifest
with its exact SHA-256. The sweep hashes and verifies the archive, then
removes it. To keep a new archive for direct reads, use the CLI.

```sh
"$TOOL" pack "$SCRATCH/inventory.json" "$SCRATCH/example.pack" gear 4096 12 114688 true
"$TOOL" verify "$SCRATCH/example.pack" "$SCRATCH/inventory.json"
"$TOOL" read "$SCRATCH/example.pack" "$ARCHIVE_ENTRY" 4089 123
```

Use the tree number and relative name for `ARCHIVE_ENTRY`, for example
`tree-00/generated/original.bin` in the small fixture. Direct reads check
structure and bounds. Use `verify` to authenticate entire files against
the inventory.

[Full Linux run](linux-results.json) · [Linux smoke](linux-smoke.json) ·
[Mac smoke](mac-results.json) · [Evidence checks](verification.log)
