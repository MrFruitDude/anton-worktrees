# Anton Worktrees (`v0.3.0-alpha.5` preview)

<!-- Written by Gemini 4 Neon (High). -->

Anton Worktrees lets ordinary, writable Git worktrees share disk blocks on Btrfs and APFS without decompressing on open. Installing this preview also enables bounded sharing of equal blocks in different revisions of tracked paths on Btrfs. The optional Bun and [Cargo output scans](docs/experimental-cargo.md) each have an environment switch. For the standard release candidate, see [v0.2.0-rc.4](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.4).

[APFS source sharing, preparation cost and qualification](docs/experimental-apfs-source.md)

## Install

Download an archive and `.sha256` from [v0.3.0-alpha.5](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5), or build from source with `cargo build --release --locked && ./target/release/strata-worktrees install`.

```sh
shasum -a 256 -c anton-worktrees-*.tar.gz.sha256 &&
tar -xzf anton-worktrees-*.tar.gz &&
./anton-worktrees install
```

Your 15-minute user service and Git workflows stay usable. [Install](docs/native-install.md)

## Opt-in Btrfs Bun worker

Enable the Bun scan with `STRATA_BUN_OUTPUTS=1`.

```sh
anton-worktrees register /path/to/repository
STRATA_BUN_OUTPUTS=1 anton-worktrees maintain
```

Default Bun hardlinks share one inode and gain zero. Only independent equal copies under `node_modules/.bun` (64 KiB to 4 MiB, kernel byte-verified) are eligible as tested. Eight-pair Btrfs rescans avoided 8.45 MB of repeated comparisons and cut warm CPU 12.73 to 9.79 ms, with no machine-wide claim. [Bun worker](docs/experimental-bun.md) · [Rescans](bench/results/bun-verified-sweeps-linux.md)

## Compatibility, rollback, and limits

Git owns branches, refs, indexes, and registration. Stock Git handles misses, hooks, `-b`, submodules, sparse seeded checkouts, filters, attributes, and unsupported settings (`STRATA_BYPASS=1` forces Git), and seeded indexes start blank. Removing `STRATA_BUN_OUTPUTS=1`, uninstalling, or rolling back to RC2 keeps worktrees usable. The worker prefers `v2`, then `v3` caches before creating `v4`, so rollback can leave a `v2` file that later runs prefer alongside newer caches. [Partial ranges](docs/experimental-partial-ranges.md)

Separate Mac APFS compression research outside this binary saved 15.5% space on T3 TypeScript files and cut reads 37.0% and writes 22.4% at higher CPU. T3 integration stays speed-gated, with RC2 warm create 1,756 ms vs stock Git 1,016 ms and T3's cache 224 ms. [Mac compression](bench/apfs-compression/README.md) · [RC2 APFS](bench/results/checkout-macos-rc2.md)

[MIT](LICENSE)
