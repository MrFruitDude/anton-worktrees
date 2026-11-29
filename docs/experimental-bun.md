# Sharing Bun files on Btrfs

The experimental Linux worker looks for independent copies under `node_modules/.bun` in registered Git worktrees. Bun often shares installed files already. This option helps when builds or installers produce separate equal files. Files retain their paths, modes and contents. Reads and writes use the normal filesystem.

Build this branch with `cargo build --release --locked`. Register a disposable repository on Btrfs and run one pass:

```sh
target/release/strata-worktrees register "$REPO"
STRATA_BUN_OUTPUTS=1 target/release/strata-worktrees maintain
```

The JSON field `bun_outputs` reports directory operations, files checked and bytes accepted by the kernel. A limited pass saves its place. Once the scan finishes, the next scan starts after an hour. Accepted bytes can include data already shared. Use physical allocation to measure storage savings.

To use the installed worker, install the binary from this branch using the [native install guide](native-install.md). Set `STRATA_BUN_OUTPUTS=1` in the worker environment. For a systemd user installation, run `systemctl --user edit strata-worktrees.service` and add:

```ini
[Service]
Environment=STRATA_BUN_OUTPUTS=1
```

The next timer invocation picks up the change. Removing that environment line disables the scan. Already shared files continue to work independently.

Each pass visits up to 512 directory entries and considers up to 64 files, within a 16 MiB submission budget. The existing whole-file scan covers 64 KiB through 4 MiB. At most four donors are tried per file. An 8,192-entry database remembers possible matching worktrees for a relative path and file size. The worker reopens both files, checks their identities and asks Btrfs to compare their bytes before sharing. Symlink paths and multiply linked files are excluded. Other package layouts and differently named copies fall outside this scan.

Larger Bun files through 256 MiB use independently checked windows of up to 4 MiB. The worker persists its offset between passes and revalidates the boot, both worktree roots, and both file identities before resuming. A changed pair yields its turn in the current sweep. Four leading windows that differ end the attempt for that donor. A window that differs stays private, while equal windows may share. The limit counts bytes submitted to the filesystem. Wall time and actual device I/O depend on the filesystem and cache state. These large scans can repeat the range comparisons on a later sweep.

For up to two hours, the worker can skip repeating a full comparison of a compressed pair already verified this boot. Both reopened identities and complete shared extent layouts must match. These skips appear in `bytes_skipped_verified_pair` and contribute zero accepted bytes. The worker keeps at most 8,192 verified pairs.

For reproducible native checks, run these probes on Btrfs:

```sh
python3 tests/bun_maintain.py --binary target/release/strata-worktrees
python3 tests/bun_hint_maintain.py --binary target/release/strata-worktrees
python3 tests/bun_verified_maintain.py --binary target/release/strata-worktrees --defrag
python3 tests/bun_large_maintain.py "$BTRFS_SCRATCH" "$ALPHA4_BINARY" target/release/strata-worktrees
```
