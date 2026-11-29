# Sealed local sccache output materialization

The standalone Rust adapter used the actual cache key and ZIP entry produced
by released sccache 0.20.1 for a 15,608,070-byte Zerocopy release library.
The release daemon recorded one Rust hit and one miss. The adapter verified
the ZIP's pinned digest and the expanded object against the compiler output.
It sealed expanded bytes with Linux fs-verity and cloned the same open file
descriptor to a private output using FICLONE. FIEMAP confirmed shared extents.
Editing one target left the other target and donor intact.

| Standalone object materialization | Median |
| --- | ---: |
| Ordinary decode and write, repeated | 31.47 ms |
| Measured seal root and output size, repeated | 1.53 ms |
| Ordinary decode and write with full SHA-256 | 100.20 ms |
| Reflink with full SHA-256 | 80.46 ms |
| First sidecar population and size-checked clone | 1,193.64 ms |

The first sidecar operation includes decode, SHA-256, fs-verity enablement,
data and directory flushes, and the first clone. Loading and validating the
captured authoritative archive is common setup and measured separately at
37.01 ms. The data uses an additional 15,608,070 logical bytes, with
15,609,856 bytes reported by st_blocks, a 126,976-byte fs-verity tree and a
256-byte descriptor. Those are file and metadata measurements. Device
allocation across the entire filesystem was outside the test.

In the size-checked arm, SHA-256 verification of the output ran after the
timer, as it did for ordinary extraction. The timed path checks the seal
root and destination length. The full-SHA variant also checks the private
clone before publishing it, so it can fall back if reading or hashing that
clone fails. Both modes use an authoritative input fixture. Portable fallback
restored equivalent bytes on an unsupported destination filesystem, missing
donor, incorrect re-sealed donor and unavailable verity population.

The standalone adapter does not alter a live sccache server. It measures an
individual compiler output, with no claim about complete compiler or Cargo
build performance. The unmodified source build of sccache 0.20.1 also
passed the separate siteprobe check. Each worktree printed its own path
while the Rust cache recorded two misses and zero hits.

[Standalone observations](results.json) · [Captured compiler entry](capture.json) ·
[Unmodified source build path check](genuine-siteprobe.json)

## Integrated worker with archive integrity checks

Both binaries were built from upstream sccache v0.20.1 with
`--no-default-features` in the debug profile. The opt-in worker snapshots
and BLAKE3-hashes the actual authoritative ZIP on a local Rust hit. It
decodes the object slots into its own private staging directory, seals
them with fs-verity and uses FICLONE to create independent outputs. It
never reads an output path to populate the sidecar. The proof retains one
archive generation and caps both the compressed snapshot and expanded
object set at 64 MiB. A changed archive or an unusable donor takes the
ordinary cache extraction or repopulation path.

| Pair and order | First hit, stock / patched | Warm median, stock / patched | First hit + 3 warm, stock / patched |
| --- | ---: | ---: | ---: |
| 1 · stock then patched | 734.79 / 1,155.37 ms | 699.67 / 685.67 ms | 2,826.80 / 3,170.19 ms |
| 2 · patched then stock | 680.57 / 1,019.85 ms | 657.61 / 605.15 ms | 2,666.81 / 2,842.29 ms |

Wrapper timing includes archive validation, population when needed, sealing
and installation. The first three warm hits make up the warm median. Warm
medians fell in both pairs, while the first four hits were slower in both
pairs after charging population. Each trial had an empty local cache and
private foreground daemon. The harness verified the Unix socket peer PID,
UID and executable, then stopped that daemon. The extra expanded .rlib
and .rmeta occupied 31,213,690 logical bytes per patched arm.

Both stock and patched builds replaced incorrect files prepared at the
public destination. An edit to the first destination after the hit did not
affect future outputs. The test also rewrote the cached .rlib's Unix mode
from 0644 to 0600 in place. The ZIP remained valid and kept its original
inode and length. Both arms emitted the new mode and identical artifact
content, with the patched arm recording fallback and repopulation. Missing
and unsealed donors fell back as well. All expected outputs preserved
distinct inodes and the mutation of one target left the others unchanged.
The path-sensitive fixture still reported its own OUT_DIR in each tree,
with two Rust misses and no sidecar activity.

An earlier prototype trusted a writable public output and only compared the cache archive's inode. The measured version above learned its donors from the verified archive snapshot and passed both mutation controls.

[Integrated observations](integrated-results.json) ·
[Verified summary](integrated-summary.json) ·
[Patch](integrated.patch) · [Harness](integrated.py)

### Build and run the integrated experiment

From this directory, set `TOOLCHAIN_BIN` to the standalone Rust 1.100.1 bin
directory, `SCRATCH` to a new private directory on the large scratch volume,
`REGISTRY_HOME` to a Cargo home with the pinned Zerocopy crate archive,
and `LOCK` to the lock file for the fixture. Extract the official upstream
v0.20.1 source to `repro-upstream` before building. [Upstream release](https://github.com/mozilla/sccache/releases/tag/v0.20.1) The upstream source
archive used here had SHA-256
`1568b19b3e9bcf911986670dbf92264100974319ddde0b1ccaeecfa82b953632`.

```sh
mkdir -p "$SCRATCH"/{cargo-home,target,tmp,baseline}
export PATH="$TOOLCHAIN_BIN:$PATH"
export RUSTC="$TOOLCHAIN_BIN/rustc"
export RUSTDOC="$TOOLCHAIN_BIN/rustdoc"
export CARGO_HOME="$SCRATCH/cargo-home"
export CARGO_TARGET_DIR="$SCRATCH/target"
export TMPDIR="$SCRATCH/tmp"
export CARGO_BUILD_JOBS=3
export ZSTD_SYS_USE_PKG_CONFIG=1

# Fetch the pinned upstream dependencies during setup.
"$TOOLCHAIN_BIN/cargo" fetch --manifest-path repro-upstream/Cargo.toml --locked --target x86_64-unknown-linux-gnu
# The two measured executables used identical offline dev-profile builds.
"$TOOLCHAIN_BIN/cargo" build --manifest-path repro-upstream/Cargo.toml --locked --offline --no-default-features --bin sccache
cp "$SCRATCH/target/debug/sccache" "$SCRATCH/baseline/sccache"
patch --dry-run -p1 -d repro-upstream < integrated.patch
patch -p1 -d repro-upstream < integrated.patch
"$TOOLCHAIN_BIN/cargo" build --manifest-path repro-upstream/Cargo.toml --locked --offline --no-default-features --bin sccache
python3 -B integrated.py --cargo "$TOOLCHAIN_BIN/cargo" --registry "$REGISTRY_HOME" --lock "$LOCK" \
  --stock "$SCRATCH/baseline/sccache" --candidate "$SCRATCH/target/debug/sccache" --output "$SCRATCH/result.json"
python3 -B verify-integrated.py "$SCRATCH/result.json"
```

The wrapper builds and fixture execute offline. Run the harness itself
from Btrfs, since it allocates disposable worktrees next to the script.
The patch applies cleanly to pristine v0.20.1 with GNU patch.
