# Anton aligned pack research kit

This standalone preview packages the experimental Git pack tools separately from Anton's worktree releases and services. Use disposable repositories and a native Git installation on your PATH. Linux artifacts use GNU libc. The x86-64 build uses Ubuntu 22.04 and the arm64 build uses Ubuntu 24.04. macOS builds use macOS 15 runners on Apple Silicon and Intel.

## Install

Download the archive for your platform and its adjacent `.sha256` file. All four published archives passed checksum and architecture checks. The downloaded Linux x86-64 and Apple Silicon tools also ran on Btrfs and APFS. [Research prerelease](https://github.com/MrFruitDude/anton-worktrees/releases/tag/aligned-pack-v0.1.0-alpha.1) · [Package verification](released.json)

Run these commands in the download directory, replacing `$ARCHIVE` with the archive filename.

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
(set -C; ./aligned-pack --bind-map "$PACK" "$MANIFEST" > "$SPANS")
git -C "$REPO" index-pack --strict "$PACK"
./mac-aligned-pack "$SINGLETON" "$BLOB_OID" "$SOURCE_FILE"
./aligned-pack-transform "$INPUT_IDX" "$BASE_OIDS" "$PWD/aligned-pack" "$TRANSFORMED"
```

On Linux Btrfs, pin the pack path and its bound map on the same filesystem as the worktrees before running `./aligned-share "$PACK" "$SPANS" "$REPO"`. Use `--related` to opt in to comparing same-path blobs across revisions. Native Git repack and GC can replace pack identities. Regenerate the map after a pack changes. The source checkout contains the experiment reports and format limits.

## Linux physical pack layouts

On Linux Btrfs with 4 KiB blocks, `--clone-layout` and `--pack-readback` create the same standard pack bytes and bound span map as the buffered writer while cloning matching donor ranges during construction. Both modes require regular source files on the same Btrfs filesystem as the output. The readback mode checks cloned object bytes against their Git blob OIDs through the completed private pack.

Use fresh staging paths on the test repository's filesystem and choose one physical mode per pack. The writer publishes a new pack and refuses an existing output. Shell noclobber protects the existing map on a rerun.

```sh
(set -C; ./aligned-pack --bind-map --clone-layout "$CLONE_PACK" "$MANIFEST" > "$CLONE_SPANS")
git -C "$REPO" index-pack --strict "$CLONE_PACK"

(set -C; ./aligned-pack --bind-map --pack-readback "$READBACK_PACK" "$MANIFEST" > "$READBACK_SPANS")
git -C "$REPO" index-pack --strict "$READBACK_PACK"
```

Index by pathname to keep the pack inode and its shared ranges. When installing in a disposable Git object store, move the verified pack and index under the returned `pack-<id>` basename on the same filesystem with no-replace semantics. A pack piped through standard input gets a new inode. Keep each map paired with the pack that produced it.

## CI and prereleases

Source pushes, research tag pushes and manual runs build four native artifacts. The workflow publishes only when manually dispatched with **Publish research artifacts** enabled and an existing `aligned-pack-v*` tag selected as the ref. For example, after inspecting a completed build run:

```sh
gh workflow run aligned-packs.yml --ref "$TAG" -f publish_prerelease=true
```

The release job verifies all four archive checksums before creating the separate prerelease.
