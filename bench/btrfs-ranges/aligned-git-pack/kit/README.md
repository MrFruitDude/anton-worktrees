# Anton aligned pack research kit

This standalone preview packages the experimental Git pack tools separately from Anton's worktree releases and services. Use disposable repositories and a native Git installation on your PATH. Linux artifacts use GNU libc. The x86-64 build uses Ubuntu 22.04 and the arm64 build uses Ubuntu 24.04. macOS builds target macOS 15 on Apple Silicon and Intel.

## Install

Download the archive for your platform and its adjacent `.sha256` file from the workflow run or research prerelease. Run these commands in the download directory, replacing `$ARCHIVE` with the archive filename.

```sh
shasum -a 256 -c "$ARCHIVE.sha256"
tar -xzf "$ARCHIVE"
cd "${ARCHIVE%.tar.gz}"
shasum -a 256 -c SHA256SUMS
```

Run the extracted binaries directly. `BUILDINFO` records the source commit, build target and Rust version.

## Use

| Command | Input and result |
| --- | --- |
| `aligned-pack` | Takes a tab-separated manifest of SHA-1 blob OIDs and absolute file paths. Emits a standard Git pack and aligned range receipts. |
| `mac-aligned-pack` | Makes a one-blob pack using a whole-file clone on APFS or Btrfs. Compressible header space is required. Exit status 2 means the input is ineligible. |
| `aligned-pack-transform` | Takes an existing Git pack index and a newline-separated list of non-delta blob OIDs. Re-encodes selected bases and preserves the reachable object graph. |
| `aligned-share` | Compares and shares matching bytes between a bound pack and existing Git worktrees. Available on Linux Btrfs. |

Examples below assume absolute paths to disposable fixture data and outputs. Generate a fresh bound map alongside its pack.

```sh
./aligned-pack --bind-map "$PACK" "$MANIFEST" > "$SPANS"
git -C "$REPO" index-pack --strict "$PACK"
./mac-aligned-pack "$SINGLETON" "$BLOB_OID" "$SOURCE_FILE"
./aligned-pack-transform "$INPUT_IDX" "$BASE_OIDS" "$PWD/aligned-pack" "$TRANSFORMED"
```

On Linux Btrfs, pin the pack path and its bound map on the same filesystem as the worktrees before running `./aligned-share "$PACK" "$SPANS" "$REPO"`. Use `--related` to opt in to comparing same-path blobs across revisions. Native Git repack and GC can replace pack identities. Regenerate the map after a pack changes. The source checkout contains the experiment reports and format limits.

## CI and prereleases

Source pushes, research tag pushes and manual runs build four native artifacts. The workflow publishes only when manually dispatched with **Publish research artifacts** enabled and an existing `aligned-pack-v*` tag selected as the ref. For example, after inspecting a completed build run:

```sh
gh workflow run aligned-packs.yml --ref "$TAG" -f publish_prerelease=true
```

The release job verifies all four archive checksums before creating the separate prerelease.
