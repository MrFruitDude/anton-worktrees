# Install Anton Worktrees with Homebrew

The tap uses the existing Anton Worktrees repository and pins version `0.2.0-rc.7` with archive SHA-256 checksums. It selects the native download for Apple Silicon or Intel Macs, and the static musl download for ARM64 or x86-64 Linux.

```sh
brew tap mrfruitdude/anton-worktrees https://github.com/MrFruitDude/anton-worktrees.git
brew install mrfruitdude/anton-worktrees/anton-worktrees
brew test mrfruitdude/anton-worktrees/anton-worktrees
```

The tap downloads the project checkout once. In the Linux verification, that used about 74 MiB including Git history, plus about 3 MiB for the installed CLI. The [release archive install](native-install.md#install-or-upgrade) skips the tap checkout. [Verification](../bench/btrfs-ranges/worker-cost/installed-git/homebrew/README.md)

## Activate maintenance

Homebrew installs the CLI. To set up the background service and per-user Git adapter, run the native installer from a logged-in macOS GUI session or a Linux session with a running systemd user manager.

```sh
"$(brew --prefix mrfruitdude/anton-worktrees/anton-worktrees)/bin/anton-worktrees" install
```

See [native setup](native-install.md) for selecting repositories and enabling the Git adapter on your shell’s PATH.

## Upgrade

```sh
brew update
brew upgrade mrfruitdude/anton-worktrees/anton-worktrees
```

If you activated maintenance, rerun the activation command to update the private service executable. It retains your registered repositories and cached seeds.

## Uninstall

If you activated maintenance, remove it first. If you enabled multiple shells, run `disable-shell` in each before removing the service. See [native removal](native-install.md#remove) for what is retained.

```sh
"$HOME/.local/bin/anton-worktrees" uninstall
```

Remove the Homebrew package and tap.

```sh
brew uninstall mrfruitdude/anton-worktrees/anton-worktrees
brew untap mrfruitdude/anton-worktrees
```
