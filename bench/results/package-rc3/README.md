# RC3 public package verification

All six archives from the [RC3 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.3) matched their published SHA-256 sidecars and GitHub digests. Each contained the expected architecture, license, binary and command alias. Both Linux musl binaries had no dynamic loader or shared-library dependencies. The tagged build ran the native Git and restart tests on Intel and ARM64 macOS, and Intel and ARM64 Linux for both glibc and musl. [Archive digests](assets.json) · [Native CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46192085105)

| Downloaded binary | Verified locally |
| --- | --- |
| Linux x86-64 musl | Upgraded a private RC2 install in place. The registered repo and shell profile survived. Upgrade maintenance shared 262,144 bytes and a real systemd user job shared a further 262,144 bytes. Native Git independently edited, restored, moved and removed a worktree. Uninstall removed the service files and links. The same static executable ran on Debian 11 and 12. [Linux upgrade](linux.json) · [Debian](debian.txt) |
| Apple Silicon | Installed in a private home. A real LaunchAgent warmed the seed and the installed Git adapter served a hit. The independent edit, restore, move, removal and uninstall passed. [Mac install](mac.json) |

Both downloaded executables recovered a queued non-HEAD revision and reclaimed a populated, interrupted seed after SIGKILL. An orphaned Git process could not enter the next attempt. Fixed installer service names were isolated with fixture wrappers. Real scheduler jobs used disposable names. [Linux restart](linux-restart.json) · [Mac restart](mac-restart.json) · [Reproduction](../../../tests/warm_restart.py)
