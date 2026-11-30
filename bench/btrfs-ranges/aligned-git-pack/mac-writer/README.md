# Same-offset Git pack on a whole-file clone

`mac-aligned-pack` writes a single-blob SHA-1 Git v2 pack. It first creates a private whole-file clone next to the output using macOS `fclonefileat` or Linux `FICLONE`. It reads that snapshot sequentially and overwrites only the header pages and the trailer. The source remains unchanged. A same-filesystem hard link publishes the validated inode atomically without replacing an existing file. This is an experimental pack generator for disposable data.

In each 64 KiB input stripe, the first 4 KiB holds the original header bytes encoded as raw DEFLATE, optional non-output padding blocks, and the next stored-block header. The stored payload begins at the same byte offset as it did in the source. The first stripe also holds the Git and zlib headers. A short tail uses raw DEFLATE Finish. The writer hashes the original blob, the bytes emitted into the pack, and the Adler checksum in one buffered pass. A stripe that cannot fit its reservation, or an input without a complete payload page, exits with code 2 and preserves the source. Source OID mismatches and publication errors exit with code 1.

```sh
cargo build --release --locked --manifest-path bench/btrfs-ranges/aligned-git-pack/mac-writer/Cargo.toml
mac-aligned-pack OUTPUT.pack SHA1-BLOB-OID SOURCE > spans.tsv
git -C "$DISPOSABLE_REPOSITORY" index-pack --stdin --strict < OUTPUT.pack
```

Each receipt has four tab-separated fields, blob OID, pack offset, source offset and byte count. Equal offsets and page-sized lengths describe untouched pages. A receipt describes layout. It does not promise that a particular filesystem retained those physical blocks after copy-on-write.

## Linux qualification

All eight selected public T3 TypeScript blobs passed strict native Git index-pack, independent zlib decoding, exact cat-file, full fsck, and the one-object check. The host used disposable Btrfs directories with compression disabled for the FIEMAP test. All 110 advertised ranges retained their exact source physical addresses, totaling **6,549,504 of 7,016,165 input bytes**. The eight complete packs totaled **7,014,694 bytes**. Aggregate writer time was 78.6 ms wall and 51.1 ms CPU across the eight invocations. The scope excludes fixture extraction and Git verification. [Raw qualification](results.json)

Synthetic cases covered the smallest eligible input, exact stripe boundaries, a partial stored payload, and short final stripes. Random headers declined cleanly in the first, later, and final positions. The verifier also checked a wrong expected OID, source mutation after calculating an OID, an existing regular output, a dangling destination symlink, and private stage cleanup. [Verifier](qualify.py)

```sh
python3 -B bench/btrfs-ranges/aligned-git-pack/mac-writer/qualify.py \
  --writer "$MAC_ALIGNED_PACK" --bundle "$FIXTURE_BUNDLE" \
  --scratch "$PRIVATE_SCRATCH" --output "$OUTPUT"
```

## Native macOS qualification

An Apple Silicon MacBook Pro (Mac16,5, macOS 27.2.1, APFS) built the pinned Rust crate offline with its existing toolchain. Homebrew Git 2.55.0 verified all eight public blobs and all five positive synthetic cases. Every successful pack matched its Linux counterpart byte for byte by SHA-256. The random-header and publication rejection controls passed. The eight public invocations totaled 424.1 ms wall and 129.8 ms CPU. This smoke covers native cloning, the emitted format and interoperability. Physical APFS retention is a separate measurement. All remote and local trial scratch was removed. [MacBook observations](macos.json)
