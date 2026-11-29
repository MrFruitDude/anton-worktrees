# Sharing Cargo build outputs on Btrfs

This optional Rust worker shares identical compiled dependency libraries in ordinary, registered Git worktrees. Cargo continues to use its own local build directories. Programs and Git open files normally.

Use this experimental build on Linux with Btrfs. From the repository checkout, install and register a repository, then run a bounded pass.

```sh
cargo build --locked --release
./target/release/strata-worktrees install
anton-worktrees register "$REPO"
STRATA_CARGO_OUTPUTS=1 anton-worktrees maintain
```

For automatic maintenance, run `systemctl --user edit strata-worktrees.service` and enter:

```ini
[Service]
Environment=STRATA_CARGO_OUTPUTS=1
```

The user timer applies the setting on its next invocation. Removing the setting disables new scans. Each worktree keeps its original files and inodes when sharing stops.

The worker checks regular, single-link `.rlib` and `.rmeta` files in debug and release builds under the repository’s `target` directory. It recognizes the classic `<profile>/deps` layout and Cargo 1.100’s `<profile>/build/<package>/<unit>/out` layout. For a build unit, the library filename must carry the same 16-digit hexadecimal ID as its directory. Candidates must have the same relative path and size in another registered checkout. A Linux kernel comparison verifies equal bytes before sharing. Subsequent edits use ordinary copy-on-write. Each layout and profile resumes independently across passes. The two profiles and the existing optional Bun scan share a per-pass ceiling of 512 directory operations, 64 checked files and 16 MiB of comparison or verified-skip work. Full scans become eligible again after one hour.

Files from 64 KiB through 4 MiB use whole-file comparisons. For larger files through 256 MiB, the worker checks up to 4 MiB at a time. It saves the current offset, reopens both files and checks their identities before resuming. Four different leading windows end an attempt for that donor. Matching windows can share independently. Previously saved scans remain valid. The worker skips linked primary outputs, custom profiles, nested packages and external target directories.

To prefer cached large artifacts, set `STRATA_CARGO_LARGE_RESIDENT_ONLY=1` alongside `STRATA_CARGO_OUTPUTS=1`. On supported 64-bit x86 and Arm Linux kernels, the worker probes both files with `cachestat` before submitting a large range. Cold or partially cached ranges count toward `large_bytes_skipped_cold`. When the cache probe is unavailable, the range counts toward `large_bytes_deferred_cache_probe`. Both count against the per-pass byte ceiling. After an empty destination window, a whole-file probe can establish that no pages of the destination are cached. In that case the worker defers the file and its remaining donor attempts. `large_files_deferred_cold` and `large_file_bytes_deferred_cold` report those deferrals, which use the file budget. Deferred work is eligible on the next hourly sweep. The resident-only cursor is independent of the default scan. Small Cargo files and the Bun scan use their existing rules. Residency is a snapshot. Eviction can occur before the kernel comparison, and dirty pages may cause writeback.

Inspect `cargo_outputs.debug` and `cargo_outputs.release` in the maintenance JSON for accepted bytes and verified skips. Accepted bytes measure logical kernel comparisons. The physical return depends on compression, other references and filesystem metadata. [Measurements and Cargo tests](https://github.com/MrFruitDude/anton-worktrees/tree/main/bench/cargo-outputs)
