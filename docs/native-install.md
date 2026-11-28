# Install Anton Worktrees

Anton Worktrees installs one Rust executable under both `anton-worktrees` and the original `strata-worktrees` name. It uses your existing Git. On Linux, installation requires a running systemd user manager. On macOS, install from a logged-in GUI session.

## Install or upgrade

Download the archive and its matching `.sha256` file for your operating system and processor from [GitHub Releases](https://github.com/MrFruitDude/anton-worktrees/releases). The release candidate includes four native builds. Both Linux archives require glibc 2.39 or later. On a system with an older glibc, use the source build below.

| System | Archive target |
| --- | --- |
| Apple Silicon Mac | `aarch64-apple-darwin` |
| Intel Mac | `x86_64-apple-darwin` |
| Linux x86-64 with glibc | `x86_64-unknown-linux-gnu` |
| Linux ARM64 with glibc | `aarch64-unknown-linux-gnu` |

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

On Btrfs, the timer can find existing Git worktrees under watched directories and share identical tracked data. On APFS, enable the Git adapter and warm a registered repository to share blocks during new checkouts. Standard Git handles unsupported cases.

## Enable Git on PATH

```sh
"$HOME/.local/bin/anton-worktrees" enable-shell
"$HOME/.local/bin/anton-worktrees" warm
```

Open a new shell and run `command -v git`. It should point to `bin/git` inside the state directory. Bash uses its first login profile (`.bash_profile`, `.bash_login` or `.profile`) and `.bashrc`. Zsh uses `.zprofile` and `.zshrc` under `ZDOTDIR` or your home. Other shells can prepend the state directory’s `bin` to PATH manually.

Apps must inherit that PATH to use seeded creation. A macOS GUI app launched independently of the shell can have its own PATH. An app that calls Git by absolute path will use ordinary Git. Linux background sharing can still process its registered Btrfs worktrees. The seeded adapter also requires Git to report both `GIT_ATTR_SYSTEM` and `GIT_ATTR_GLOBAL` in `git var -l` so it can check for external checkout rules.

## Remove

```sh
"$HOME/.local/bin/anton-worktrees" uninstall
```

Uninstall removes the owned service, command links and the active shell’s managed PATH block. If you enabled multiple shells, run `disable-shell` in each before uninstalling. Registrations, private caches and versioned releases are retained. A modified PATH block or a conflicting service or symlink stops the operation and identifies the conflict.
