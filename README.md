# Anton Worktrees

This experimental branch automatically reuses a compatible APFS seed when preparing another revision. Install the Rust binary, register the repository and enable the existing Git adapter as described below. A first checkout of an uncached revision still uses stock Git. The next maintenance pass consumes that request, and subsequent eligible checkouts share the prepared files. For deterministic testing, run `anton-worktrees maintain` after each first checkout. Linux continues to use its native Btrfs worker.

The storage prototype preserved unchanged blocks in edited files. In matched packaged T3 trials, charging every first miss and seed warm saved 5.4% to 5.9% of the whole volume, increased writes about 14%, and produced no repeatable checkout speedup. Those trials used a manually selected donor. This branch adds automatic selection and recovery, verified through the installed Git adapter on macOS. [Method and full native T3 comparison](https://github.com/MrFruitDude/anton-worktrees/blob/main/bench/apfs-pages/holdout/README.md)

Anton Worktrees lets ordinary, writable Git worktrees share disk blocks on Btrfs and APFS. Files stay in their normal format with no decompression on open. Editors, compilers, and Git read them directly, and editing one copy allocates private blocks only for that file. This README covers the Rust release candidate (`0.2.0-rc.1`).

![Space used by 40 edited worktrees](bench/figures/rust-worktree-storage.png)

## Benchmarks

Across four paired trials of 40 edited worktrees, the shared-seed Btrfs fixture used 17.12 MiB with Anton versus 336.81 MiB with stock Git (19.67× on file-data extents, excluding filesystem metadata). APFS fixtures measured 7.52× to 10.49× on whole private volumes including metadata. Savings depend on shared tracked content and edits. [Storage measurements](bench/results/rust-40.md)

Seeded checkouts wrote fewer bytes and read more during first status. Background-only Btrfs maintenance also used more CPU and wrote more bytes. [Device I/O](bench/results/device-io-rc.md) · [Background maintenance](bench/results/device-io-background.md)

On T3's own Mac server-source fixture, median warm creation took 413 ms with stock Git, 481 ms with T3's built-in cache, and 979 ms with Anton RC1. Warm browser opens took 31 to 32 ms in all three arms. [T3 cache comparison](bench/results/t3-builtin-cache.md) · [Working ledger](WORKING-LEDGER.md)

## Install

Download the archive and its matching checksum for your system, then run these commands in that directory. [GitHub Releases](https://github.com/MrFruitDude/anton-worktrees/releases)

```sh
shasum -a 256 -c anton-worktrees-*.tar.gz.sha256 &&
tar -xzf anton-worktrees-*.tar.gz &&
./anton-worktrees install
```

Or build from source with `cargo build --release --locked && ./target/release/strata-worktrees install`. This installs `~/.local/bin/anton-worktrees` and schedules user-level maintenance every 15 minutes. The installation guide covers system requirements, upgrades and `STRATA_HOME`. [Installation guide](docs/native-install.md)

## Quick start

```sh
anton-worktrees watch "$HOME/Projects"
anton-worktrees register /path/to/repository
```

On Linux (Btrfs), the systemd timer scans watched roots and deduplicates existing worktrees with `FIDEDUPERANGE`, even when apps call Git by absolute path. The shell adapter is optional. On macOS (APFS), sharing applies only to new checkouts through the Git PATH adapter from a warmed seed, and `watch` enrolls eligible repositories when the adapter runs. After registering your repository, run the following commands and open a new shell.

```sh
anton-worktrees enable-shell
anton-worktrees warm
```

## Compatibility and uninstall

Git owns branches, refs, indexes, and registration. Stock Git handles cache misses, checkout-related hooks, custom hook paths, `-b` creation, submodules, sparse checkouts, external attributes, filters and unsupported settings. Set `STRATA_BYPASS=1` to force stock Git. Seeded indexes start with blank stats so first status verifies content. Ignored outputs, untracked files, and separate clones are out of scope.

```sh
anton-worktrees clear-seeds
anton-worktrees uninstall
```

Existing worktrees stay usable. [MIT](LICENSE)
