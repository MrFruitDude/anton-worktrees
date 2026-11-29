# Anton Worktrees v0.3.0-alpha.3 package qualification

![APFS storage after 40 cold-start worktrees and measured time until the T3 cache was ready](../../figures/alpha3-apfs.png)

The tested source-sharing code matches the APFS implementation in this release. The left panel covers one 40-worktree trial per route. The right panel measures a separate prototype inside T3’s cache in two trial orders. [Capacity measurements](../apfs-source-rc4/strict-provenance/README.md) · [T3 cache measurements](../../apfs-native-source-sharing/README.md) · [Chart source](../../figures/alpha3_apfs.py)

The release tag resolved to `d911fcf5b105fc2b8e3be01cd29d0857067d7d2c` before and after download. The tagged build passed all six native configurations and published six archives. Each archive, checksum sidecar and unpacked binary matched the recorded SHA-256. Both Linux musl binaries were static. GitHub reported release-level immutability disabled, so use the recorded digest to pin an asset. [Release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.3) · [Tagged build](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46207777734) · [Asset digests](assets.json)

| Platform | Packaged runtime evidence |
| --- | --- |
| Linux x86-64 musl, Btrfs | The downloaded binary shared 262,144 logical Cargo output bytes across debug and release in three passes, with sharing off by default and edits isolated. The installed binary also passed the opt-in Bun control, independent edits, ordinary Git move and remove, and uninstall. The packaged systemd files passed the parser. The installer used a fixture wrapper around the fixed names, and a unique transient systemd user job exercised runtime. |
| macOS arm64, APFS | The installed binary passed a warm and a seed hit through a disposable LaunchAgent, with independent edits and ordinary Git edit, status, move and remove. The installer used a fixture wrapper around its fixed label and passed uninstall. |

[Linux Cargo control](cargo-control.json) · [Linux installer and scheduler](installed-linux.json) · [Mac installer and scheduler](installed-mac.json)

A separate native LaunchAgent run on the same public macOS binary verified source-to-seed and repeat checkout clone matches for all 12 files (191,180 logical bytes). Git modes and index, native edit and restore, and unloading the job all passed. [LaunchAgent sharing receipt](launchd-sharing.json)
