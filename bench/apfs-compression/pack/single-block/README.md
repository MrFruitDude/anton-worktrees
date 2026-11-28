# Single-block APFS resource-fork feasibility

The inline experiment stores a complete Git zlib stream in `com.apple.decmpfs` type 3, which is limited to a 3,802-byte attribute. This follow-up puts larger original streams into one type-4 APFS resource-fork block. The normal file read returns the original bytes. The Rust materializer copies the original stream directly and does not inflate or recompress it.

## Corpus coverage

The pinned T3 server corpus has 1,615 TypeScript paths and 1,615 distinct blobs. Of 1,548 full Git blob objects, 1,112 streams fit the type-3 attribute. Of the 436 larger streams, 354 meet all type-4 limits: logical file size at most 65,536 bytes and original zlib stream larger than 3,786 bytes but smaller than the logical file. They cover 10,460,517 logical bytes with 2,405,864 bytes of original compressed payload. We skip 82 files over one block and all 67 delta objects.

## APFS correctness smoke

On macOS 27.0.1 arm64, the Rust prototype materialized all 354 candidates on a private APFS image. Reads matched the published SHA-256 and Git blob SHA-1, and modes matched for all files. The decmpfs header and one-entry resource-fork block table parsed for every output. Each resource fork contained the exact original Git zlib bytes, verified byte-for-byte. A `clonefile` copy was read and edited without changing its source. Stock Git added and committed the compressed files, made a linked worktree, and passed clean status, hash, and mode checks for all 354 files.

This is a format feasibility result, not a performance or storage comparison. It is APFS-only, uses new ordinary files, and does not preserve arbitrary xattrs, ACLs, timestamps, or existing resource forks. It trusts the locally generated fixture bundle during materialization; the separate verifier checks the complete readback. It does not cover multiblock files, delta objects, Git attributes or filters, symlinks, or mixed metadata. No timing runs were made.

The binary resource-fork layout follows libarchive's native writer: [archive_write_disk_posix.c](https://github.com/libarchive/libarchive/blob/master/libarchive/archive_write_disk_posix.c). The 16-byte decmpfs attribute stores the `cmpf` magic, type 4, and uncompressed length. The resource fork has a 260-byte header, a little-endian single-block count and `(offset=12,length)` record, the original stream beginning at byte 272, and libarchive's 50-byte footer.

## Reproduce

Use the pinned public catalog and tracked-content manifest instructions in [the inline pack-reuse guide](../inline/README.md). Keep its disposable scratch directory and catalog. Then, from this directory, run the extractor against that catalog's bare Git directory:

```sh
source_dir=$(pwd -P)
manifest="$source_dir/../../../results/t3-source-corpus-linux-btrfs.json.gz"
python3 extract_fork.py \
  --repo "$scratch/catalog/.git" \
  --manifest "$manifest" \
  --output "$scratch/resource-candidates.bin"
rustc -O --edition 2024 materialize.rs -o "$scratch/materialize"
```

On macOS, run the writer and verifier in a fresh APFS image. Use the disposable scratch directory from the inline guide.

```sh
mount="$scratch/single-block-mount"
mkdir "$mount"
hdiutil create -quiet -size 512m -fs APFS -type SPARSE "$scratch/single-block.sparseimage"
diskutil image attach --nobrowse --mountOptions owners,noatime --mountPoint "$mount" "$scratch/single-block.sparseimage"
trap 'hdiutil detach -quiet "$mount"' EXIT
mkdir "$mount/tree"
"$scratch/materialize" "$scratch/resource-candidates.bin" "$mount/tree"
python3 verify.py \
  --bundle "$scratch/resource-candidates.bin" \
  --tree "$mount/tree" \
  --scratch "$mount"
```

The extractor independently checks the packed stream against both the manifest SHA-256 and Git SHA-1 OID. The writer and verifier are isolated from the public inline implementation. No fixture bundle, compiled binary, commits, or service changes are included.

[Coverage counts](coverage.json) · [Mac validation record and hashes](validation.json)
