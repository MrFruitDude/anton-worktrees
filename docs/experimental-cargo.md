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

The worker checks regular, single-link `.rlib` and `.rmeta` files directly inside `target/debug/deps` and `target/release/deps`. Candidates must have the same relative path and size in another registered checkout. A Linux kernel comparison verifies equal bytes before sharing. Subsequent edits use ordinary copy-on-write. Independent debug and release cursors resume across passes. The two profiles and the existing optional Bun scan share a per-pass ceiling of 512 directory operations, 64 checked files and 16 MiB of comparison or verified-skip work. Full scans become eligible again after one hour.

The file window is 64 KiB through 4 MiB. Larger libraries, linked primary outputs, nested packages, custom profiles and external target directories remain under Cargo's normal management. This Linux opt-in has no effect on macOS. Use `cargo_outputs.debug` and `cargo_outputs.release` in the maintenance JSON to inspect accepted and skipped work. Accepted logical bytes can include a previously shared file. [Read-only inventory, physical scope and native Cargo tests](https://github.com/MrFruitDude/anton-worktrees/tree/main/bench/cargo-outputs)
