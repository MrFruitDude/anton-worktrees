# Anton Archive

This Rust command collects the contents of regular files from several directories into one archive. Identical files share a stored recipe. Similar blocks can refer back to up to two earlier blocks. You can check an archive or extract one entry on Linux or macOS without mounting it.

## Install

Download the archive for your machine and its adjacent SHA-256 file from the [archive tools preview](https://github.com/MrFruitDude/anton-worktrees/releases/tag/archive-v0.1.0-alpha.2). From the download directory, substitute the name of your archive below.

```sh
file=anton-archive-aarch64-apple-darwin.tar.gz
shasum -a 256 -c "$file.sha256"
tar -xzf "$file" anton-archive
./anton-archive --version
```

Release CI builds on Ubuntu 22.04 for x86-64, Ubuntu 24.04 for ARM64, and macOS 15 for Intel and Apple Silicon. Linux binaries use glibc.

To build from a source checkout, run `cargo install --locked --path crates/anton-archive`.

## Capture and recover file contents

For a faster full check of archives with repeated blocks, run `anton-archive check builds.anton --cache`. It can retain up to 24 MiB for decoded blocks and their lookup table. In four Linux pairs, median checking time fell from 7.90 to 6.13 seconds. Peak process memory rose from about 5.6 to 29.8 MiB. Plain `check` uses the low-memory path. [Measurements](../bench/cargo-outputs/mixed/chunks/check-cache/README.md)

Select idle build-output directories you control. Both input directories below must contain only directories and regular files.

```sh
anton-archive create builds.anton worktree-a/target/debug/deps worktree-b/target/debug/deps
anton-archive check builds.anton
anton-archive list builds.anton
anton-archive extract builds.anton 'tree-01/example.rmeta' recovered.rmeta
```

Replace the entry name with one from the listing. The first directory is `tree-00`. A checked extraction creates a private file at a new destination. Choose a destination filesystem that enforces private Unix file permissions. The tool leaves inputs in place. You can run the same check on the other operating system.

The archive stores file names, lengths and content hashes. Modes, timestamps, empty directories and other filesystem metadata require separate preservation. Capture rejects links, special files and non-UTF-8 names. It does not freeze a running build. Each archive supports up to 4,096 files, 256 MiB per file and 512 MiB of distinct uncompressed blocks. The checksums detect damage. Verify the expected archive digest separately when its origin matters.

For large sets with a prepared [Cargo inventory](../bench/cargo-outputs/mixed/inventory.py), run `anton-archive create-indexed INVENTORY NEW_ARCHIVE` to train a global dictionary and compare each captured file with its pinned size and hash. This mode needs enough distinct sample data for training. The index is limited to 32 MiB, 262,144 distinct chunks and 1,048,576 recipe references.

The directory command hashes each file as it reads it and skips global dictionary training. The [11.15× experiment](../bench/cargo-outputs/mixed/chunks/two-hop/README.md) used an inventory, a trained dictionary, 12 Linux worktrees and an experimental mount. The [background worktree package](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5) supplies the existing OS service.
