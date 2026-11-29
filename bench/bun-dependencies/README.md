# Bun dependency files on Btrfs

Across three Git worktrees, three independently generated copies of a 1 MiB file occupied 3 MiB. Anton’s kernel comparison reduced them to 1 MiB in all four trials. Each worktree kept its original inode and an edit stayed local. Stock Bun had already shared the installed package payload in both tested backends.

| Three worktrees, 1 MiB payload each | Before | After comparison | An in-place edit stayed local |
| --- | ---: | ---: | --- |
| Installed by Bun’s default backend | 1 MiB | 1 MiB | No, all three names referenced one inode |
| Installed with Bun copyfile | 1 MiB | 1 MiB | Yes, three separate inodes |
| Independently generated equal files | 3 MiB | 1 MiB | Yes |
| Independently generated unequal files | 3 MiB | 3 MiB | Yes |
| Already cloned control | 1 MiB | 1 MiB | Yes |

Four trials alternated backend order. Each had three native Git worktrees and a private warm package cache. All twelve frozen installs ran offline with Bun 1.4.4 against a local tarball. Git status stayed clean, and the package resolved in every worktree. Median install wall time and child CPU were 8.6 and 3.8 ms for the default backend, and 9.7 and 4.0 ms for copyfile. The sample contains one package on one host.

The original Rust example takes explicitly named files in the synthetic package directory. The opt-in Linux worker now discovers eligible files automatically in registered worktrees. A later experiment extends coverage to single-linked files up to 256 MiB and avoids most device reads when rescanning unchanged files. [Large-file benchmarks and background setup](large/README.md)

Allocation is the union of physical file-data extents for the three payloads in each row. The disposable fixture disabled compression and used dense data so FIEMAP could resolve physical offsets. The host’s cache, Git catalog and filesystem metadata are outside this measurement. The kernel accepted 2 MiB even for already cloned files. Those calls saved zero additional bytes. The report measures actual allocation before and after each comparison. [Raw results](results.json) · [Rust example](../../examples/bun-pairs.rs) · [Bun install backends](https://bun.com/docs/pm/cli/install)

Run from the repository root on Btrfs with Bun and Git on PATH.

```sh
cargo build --locked --release --example bun-pairs
python3 bench/bun-dependencies/measure.py --helper target/release/examples/bun-pairs --scratch . --output /tmp/anton-bun.json
```
