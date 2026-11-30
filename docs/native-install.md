# Install Anton Worktrees

Anton Worktrees installs one Rust executable under both `anton-worktrees` and the original `strata-worktrees` name. It uses your existing Git. On Linux, installation requires a running systemd user manager. On macOS, install from a logged-in GUI session.

## Install or upgrade

Homebrew users can install a package that selects the appropriate release archive and verifies its checksum. [Homebrew installation](homebrew.md)

Download the archive and matching `.sha256` for your system. On older Linux distributions, choose the static musl build. The RC7 x86-64 musl binary started on Debian with glibc 2.31 and 2.36. The x86-64 GNU build requires glibc 2.34 and started on 2.36. The ARM64 GNU build declares a glibc 2.39 requirement. [RC7 packages](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.7) · [Six package checksums](../bench/btrfs-ranges/worker-cost/installed-git/release-assets.json) · [Linux startup checks](../bench/btrfs-ranges/worker-cost/installed-git/linux-startup.json)

| System | Archive target |
| --- | --- |
| Apple Silicon Mac | `aarch64-apple-darwin` |
| Intel Mac | `x86_64-apple-darwin` |
| Linux x86-64 with glibc | `x86_64-unknown-linux-gnu` |
| Linux ARM64 with glibc | `aarch64-unknown-linux-gnu` |
| Linux x86-64, static musl | `x86_64-unknown-linux-musl` |
| Linux ARM64, static musl | `aarch64-unknown-linux-musl` |

In a directory containing the downloaded pair, verify and install as your own user.

```sh
shasum -a 256 -c anton-worktrees-*.tar.gz.sha256 &&
tar -xzf anton-worktrees-*.tar.gz &&
./anton-worktrees install
```

To build from the source checkout, use Cargo.

```sh
cargo build --release --locked
./target/release/strata-worktrees install
"$HOME/.local/bin/anton-worktrees" --version
```

Both routes install the user command at `~/.local/bin/anton-worktrees`. Maintenance starts on install and runs every 15 minutes.

The default state directory is `~/.local/share/strata-worktrees`. To use another directory, set `STRATA_HOME` for installation and subsequent commands. An existing state directory must be private and owned by you.

To upgrade a Python installation, run the native installer with the same home and state. It stages a complete release in `versions/`, then atomically switches `current`. Existing command and Git links keep working. The previous release, repository registrations and cached seeds stay in place. The installer checks service and link ownership before switching.

## Select repositories

```sh
"$HOME/.local/bin/anton-worktrees" watch "$HOME/Projects"
"$HOME/.local/bin/anton-worktrees" register /path/to/repository
```

On Btrfs, the timer can find existing Git worktrees under watched directories and share identical tracked data. A power loss can replay part of a directory scan. Watch settings and registered repositories are synced separately. On APFS, enable the Git adapter and warm a registered repository to share blocks during new checkouts. Standard Git handles unsupported cases.

## Enable Git on PATH

```sh
"$HOME/.local/bin/anton-worktrees" enable-shell
"$HOME/.local/bin/anton-worktrees" warm
```

Open a new shell and run `command -v git`. It should point to `bin/git` inside the state directory. Bash uses its first login profile (`.bash_profile`, `.bash_login` or `.profile`) and `.bashrc`. Zsh uses `.zprofile` and `.zshrc` under `ZDOTDIR` or your home. Other shells can prepend the state directory’s `bin` to PATH manually.

Apps must inherit that PATH to use seeded creation. A macOS GUI app launched independently of the shell can have its own PATH. An app that calls Git by absolute path will use ordinary Git. Linux background sharing can still process its registered Btrfs worktrees. The seeded adapter also requires Git to report both `GIT_ATTR_SYSTEM` and `GIT_ATTR_GLOBAL` in `git var -l` so it can check for external checkout rules.

## Embed in an existing app

The extracted executable also runs directly. An app with its own scheduler can set a private `STRATA_HOME`, register a repository once, and periodically invoke `anton-worktrees maintain`. This works on Linux without installing a systemd unit. To use seeded creation, call `anton-worktrees warm` during idle time and forward the original Git arguments with `anton-worktrees dispatch /absolute/path/to/git …`. Pass each argument separately and propagate the exit status and standard streams. [T3 integration measurements](t3-integration.md)

## Remove

```sh
"$HOME/.local/bin/anton-worktrees" uninstall
```

Uninstall removes the owned service, command links and the active shell’s managed PATH block. If you enabled multiple shells, run `disable-shell` in each before uninstalling. Registrations, private caches and versioned releases are retained. A modified PATH block or a conflicting service or symlink stops the operation and identifies the conflict.
