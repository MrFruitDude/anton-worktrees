# Anton Worktrees

<!-- README narrative drafted by Gemini 4 Neon (High). The alpha.5 and two-hop measurement paragraphs were written by Gemini 4 Neon via Google AI Studio. -->

Anton Worktrees lets ordinary, writable Git worktrees share disk blocks on Btrfs and APFS. Applications read files directly. Edits allocate private blocks for the changed copy. The Rust release candidate is `v0.2.0-rc.7`.

![Space used by 40 edited worktrees](bench/figures/rust-worktree-storage.png)

## Install

With Homebrew on macOS or Linux, install the CLI and start per-user maintenance. [Homebrew setup and upgrades](docs/homebrew.md)

```sh
brew tap mrfruitdude/anton-worktrees https://github.com/MrFruitDude/anton-worktrees.git
brew install mrfruitdude/anton-worktrees/anton-worktrees
"$(brew --prefix mrfruitdude/anton-worktrees/anton-worktrees)/bin/anton-worktrees" install
```

For a direct install, download the archive for your Mac or Linux system and its matching `.sha256` file into an empty directory. [Six native builds](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.7)

The storage preview adds source sharing on macOS and optional Cargo and Bun output sharing on Linux. [Download alpha.5](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5) · [Measurements and installation checks](bench/results/package-alpha5/README.md)

```sh
shasum -a 256 -c anton-worktrees-*.tar.gz.sha256 &&
tar -xzf anton-worktrees-*.tar.gz &&
./anton-worktrees install
```

To build from source, run `cargo build --release --locked && ./target/release/strata-worktrees install`. The installer adds `~/.local/bin/anton-worktrees`, preserves existing `strata-worktrees` paths and services, and schedules maintenance every 15 minutes. [Install guide](docs/native-install.md)

The separate Anton Archive preview is available for Linux and macOS. Its Rust CLI creates archives of regular build file contents, verifies them, and extracts individual files. Original files remain in place. See [archive tools](docs/archive-tools.md).

## Quick start

```sh
anton-worktrees watch "$HOME/Projects"
anton-worktrees register /path/to/repository
```

On Linux (Btrfs), the systemd timer scans watched roots and deduplicates existing worktrees via `FIDEDUPERANGE`, even when apps invoke Git by absolute path. On macOS (APFS), enable the Git adapter, open a new shell, and warm the registered repository. New checkouts created through that adapter can share blocks.

```sh
anton-worktrees enable-shell
anton-worktrees warm
```

## Compatibility and uninstall

Git owns branches, refs, indexes, and registration. Stock Git handles misses, checkout/index/ref hooks, custom `core.hooksPath`, `-b`, submodules, sparse seeded checkouts, filters, external attributes, and unsupported settings (`STRATA_BYPASS=1` forces Git). Seeded indexes start blank so first status verifies content ([Index](bench/results/index-compatibility.md)).

By default, Anton Worktrees operates on tracked files, while ordinary unrelated untracked files and separate clones stay out of scope. Alpha.5 adds opt-in support for selected ignored Cargo and Bun build outputs on Linux Btrfs. See [Preview setup](https://github.com/MrFruitDude/anton-worktrees/blob/v0.3.0-alpha.5/docs/experimental-cargo.md).

```sh
anton-worktrees clear-seeds
anton-worktrees uninstall
```

Existing worktrees stay usable.

## Benchmarks

[RC7 storage and checkout benchmarks](bench/btrfs-ranges/worker-cost/installed-git/README.md) · [RC6 maintenance benchmarks](bench/btrfs-ranges/worker-cost/packages.md)

On the released alpha.5 optional Linux Btrfs Cargo worker, replaying all 1,480 eligible Rust build outputs from 12 repository worktrees across two reversed pairs on fresh zstd-compressed Btrfs volumes used 353 MB with Anton versus 890 to 892 MB stock, 60% less. Cold maintenance read 649 MB and wrote 82 to 83 MB. A separate scaling fixture dominated by four copied Rust outputs per tree reached 11.02× less storage. See [Mixed worktrees](bench/cargo-outputs/mixed/README.md) and [Duplicate-heavy fixture](bench/cargo-outputs/large/README.md).

Anton Worktrees provides a Rust Linux checkpoint kit that bundles an archive writer, captures original modes and mtimes, and reopens selected Cargo files as writable paths after closing active layers. A Btrfs replay of 155 recorded size changes across 1,480 artifacts in twelve Git worktrees used 76.25 MB vs 848.61 MB stock. A separate packaged T3 terminal test had 72 verified builds. Preloading eliminated FUSE reads during all 24 builds in that group, though only three of six pairs finished sooner including preparation. [Linux kit](docs/checkpoint-tools.md) · [T3 build measurements](bench/cargo-outputs/mixed/chunks/t3-compiler/README.md)

Anton Worktrees Linux checkpoint tools alpha.5 can fork independent writable rollbacks and skip full scans on idle close. In a measured Btrfs workload with archive pages evicted, optional fs-verity mounted a sealed 77.83 MB Cargo archive in 24 versus 452 ms. The first cold 4 KiB open and read rose from 0.41 to 0.98 ms. [Setup](docs/checkpoint-tools.md) · [Mount and first-read results](bench/cargo-outputs/mixed/chunks/managed-close/verified-mount/README.md)

On a separate 128 MiB binary fixture, prepared CLI create dropped from 277 to 42 ms, while create + first status went from 982 to 1,426 ms. Runs also recorded 96 successful warm T3 thread opens with mixed latency. See [Alpha.5 measurements](bench/results/package-alpha5/README.md).

![Earlier RC1 comparison on the public T3 server corpus](bench/figures/t3-native-cache.png)

40 edited worktrees used 17.12 vs 336.81 MiB on Btrfs (19.67x file-data extents) and 7.52x to 10.49x on APFS ([Storage](bench/results/rust-40.md)). In six standalone APFS pairs, RC2 source creation was 299 ms versus stock at 439 ms, while create plus first status was 1,347 ms versus stock at 851 ms. In packaged T3 source trials, RC2 warm create RPC was 1,756 ms versus stock at 1,016 ms and the built-in cache at 224 ms. The full six-block results and limits are in [RC2 APFS](bench/results/checkout-macos-rc2.md).

Seeded checkouts wrote fewer bytes. Reads at first status raised total I/O. In the Btrfs background test, both arms recorded zero device reads and the worker increased writes and CPU. RC2 skips redundant comparisons on sparse checkouts and already shared files. [Device I/O](bench/results/device-io-rc.md) · [Background](bench/results/device-io-background.md) · [Sparse checkouts](bench/results/sparse-index.md) · [Shared files](bench/results/shared-eof.md)

Outside RC2, a Mac page-sharing prototype on matched cold-profile T3 saved 5.4% to 5.9% while writing ~14% more, keeping ordinary usage and fallback intact ([Prototype](bench/apfs-pages/holdout/README.md), [Ledger](WORKING-LEDGER.md)).

[MIT](LICENSE)
