# Experimental Git pack zlib reuse on APFS

The pinned public T3 fixture at `c48413adf9ccba9aace252012155bdc8e99b9e5a` contains 1,615 regular TypeScript files, all mode 0644, totaling 32,316,596 logical bytes. In the sampled pack layout, 1,548 were stored as full blobs and 67 as deltas. Of the full blobs, 1,112 complete zlib streams fit the 3,802-byte APFS attribute limit after the 16-byte header. They account for **68.9% of paths and 16.3% of logical bytes**. The eligible streams total 1,568,304 packed bytes for 5,281,704 logical bytes. Re-extraction reproduced the original bundle byte for byte. [Public source](https://github.com/pingdotgg/t3code/tree/c48413adf9ccba9aace252012155bdc8e99b9e5a/apps/server/src) · [Eligibility](eligible.json) · [Darwin attribute format](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/decmpfs.h)

## Verified 1,112-file materialization

Four matched triples used fresh 512 MiB APFS sparse images on Apple Silicon and alternated plain → tar → pack with pack → tar → plain. Each arm wrote the same verified bytes, OID filenames and mode 0644. Plain Rust writes used a prepared buffer bundle. Native `tar --hfsCompression` read a prepared uncompressed tar. Packed Rust writes used the original zlib stream as the data of a type-3 `com.apple.decmpfs` attribute, then set `UF_COMPRESSED`. Materialization includes process startup and input parsing. Image attach, detach, and fixture preparation ran outside it.

| Median | Plain Rust | Native tar compression | Raw pack zlib |
|---|---:|---:|---:|
| Materialization CPU | 105.385 ms | 232.198 ms | 129.054 ms |
| Materialization wall | 110.715 ms | 240.050 ms | 137.588 ms |
| APFS retained bytes over empty | 8,384,512 | 5,103,616 | 5,095,424 |
| Post-remount read and SHA-256 CPU | 71.624 ms | 117.270 ms | 124.704 ms |
| Post-remount read and SHA-256 wall | 114.434 ms | 159.091 ms | 167.926 ms |

Raw pack used **44.4% less materialization CPU than direct tar**, **22.5% more than plain writes**, and retained 3,289,088 fewer bytes than plain. All 1,112 file checksums, sizes, modes and single-link counts passed after detach and remount in each of 12 runs. Both compression arms kept the compressed flag on every file. Native `clonefile` plus an in-place edit left source bytes unchanged in three sampled files per run. Ordinary Git produced a clean worktree and all 1,112 hashes after repacking the same fixture. Whole-image space includes filesystem metadata. Post-remount read timings include metadata checks and hashing.

## Preparation costs

Git keeps its original pack. The writer copies the compressed bytes into each eligible APFS file, avoiding a second encoding pass. The pack and file still occupy separate disk blocks. Subsequent APFS checkout clones can share the cached file's data. [Git pack format](https://git-scm.com/docs/gitformat-pack)

On the Mac, parsing and verifying every complete zlib stream against SHA-256 and the Git SHA-1 blob OID took 16.760 ms CPU. Preparing the plain and tar control inputs took another 21.121 ms CPU. A separate Linux Python extraction pass against the actual pack files measured 362.068 ms CPU for index scans and lookup, 56.072 ms for record reads, CRC and headers, 51.369 ms for checking inline records, and 157.468 ms for checking larger full blobs. The pass took 929.380 ms total CPU with fixture manifest loading, output and bookkeeping. These costs were measured on different hosts and stay separate from the Mac materialization table. [Raw trials](results.json) · [Extraction timings](extraction-timings.json)

The result applies to eligible regular blobs in this pack layout. Git can choose different delta bases or compression streams on repack. The benchmark did not run T3, its cache validation, or native checkout transforms. It measures a way to lower compressed materialization CPU relative to re-compression, with separate verification and lookup costs.

## Regenerate the fixture and rerun

Use the pinned public repository history and the tracked-content manifest already checked into this repository. Git's pack layout can vary with fetch and repack. The recorded bundle SHA-256 identifies the exact input measured here. Preserve the catalog's packfiles to reproduce that input from the same layout. A new catalog still verifies all selected bytes and Git blob IDs and can produce a comparable trial with different eligibility totals. [Public corpus method](../../../results/t3-source-corpus.md) · [Tracked-content fixture manifest](../../../results/t3-source-corpus-linux-btrfs.json.gz)

Run from this directory on macOS with Git, Python 3.9 or later and Rust 1.85 or later. The measured Rust build used 1.93.0. The runner creates and removes private APFS disk images. Its scratch directory must have enough free space for the public history catalog and the disposable images.

```sh
set -eu
source_dir=$(pwd -P)
manifest="$source_dir/../../../results/t3-source-corpus-linux-btrfs.json.gz"
scratch=$(mktemp -d)
cd "$scratch"

revision=c48413adf9ccba9aace252012155bdc8e99b9e5a
git clone --filter=blob:none --no-tags --no-checkout \
  https://github.com/pingdotgg/t3code.git catalog
git -C catalog cat-file -e "$revision^{commit}" ||
  git -C catalog fetch --no-tags origin "$revision"
git -C catalog sparse-checkout set --cone apps/server/src
git -C catalog checkout --detach "$revision"

python3 -B "$source_dir/extract.py" \
  --repo "$scratch/catalog/.git" --manifest "$manifest" \
  --output "$scratch/small.bin" --timings "$scratch/extraction-timings.json" \
  > "$scratch/eligible.json"

rustc -O --edition 2024 "$source_dir/materialize.rs" -o "$scratch/materialize"
python3 -B "$source_dir/benchmark.py" --bundle "$scratch/small.bin" \
  --binary "$scratch/materialize" --output "$scratch/results.json"
```

The fixture SHA-256 in the recorded trials is `20dcbca6d3948c9f6fc549eac777389573aed55b75a748c7d46d351cc405fad8`. To require this exact input, pass it to the runner with `--expect-bundle-sha256`. The fixture bundle is generated in scratch and excluded from the repository. Input records store the 20-byte SHA-1 Git OID, 32-byte expected content SHA-256, two little-endian 32-bit lengths, and the complete packed zlib stream. The extractor supports version-2 SHA-1 pack indexes with 32-bit offsets and skips delta blobs.

- [Rust writer](materialize.rs)
- [Matched APFS runner and Git fallback](benchmark.py)
- [Pack extraction and verification](extract.py)
