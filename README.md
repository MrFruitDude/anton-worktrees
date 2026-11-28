# Anton Worktrees

Anton Worktrees lets ordinary Git worktrees share disk blocks on Btrfs and APFS. Files stay on disk in their original format. Editors, compilers and Git read them directly. Changing one copy allocates private blocks for that file.

**40 linked worktrees on APFS used 376 MB with Strata and 5.09 GB with stock Git.** That is 13.5× less physical storage in one paired run, including the original repository, indexes and private cache. All 40 branches started at the same commit. Cold creation took 7.77 seconds with Strata and 7.69 seconds with Git. Savings depend on how much tracked content is repeated. [Benchmark and raw measurements](bench/README.md)

## Install the Rust edition

```sh
git clone https://github.com/MrFruitDude/anton-worktrees.git
cd anton-worktrees
cargo build --release --locked
./target/release/strata-worktrees install
"$HOME/.local/bin/anton-worktrees" watch "$HOME/Projects"
```

The Linux timer can share blocks in existing Btrfs worktrees. On macOS, enable the Git adapter to share new APFS worktrees. The qualification ledger includes measured storage, disk traffic and T3 latency. [Native install guide](docs/native-install.md) · [Working ledger](WORKING-LEDGER.md)

## Reference implementation

The following commands and the 40-worktree benchmark describe the earlier Python and C implementation.


Requires Python 3.9+, a C compiler, recent Git, and a user session with systemd or launchd. For checkout sharing, keep the private cache and new worktrees on the same Btrfs filesystem or APFS volume. The Linux background worker supports Btrfs on x86-64 and ARM64.

```sh
git clone https://github.com/MrFruitDude/anton-worktrees.git
cd anton-worktrees
./strata.py install
./strata.py register /path/to/repository
```

**Linux.** The user timer runs every 15 minutes. It can share equal ranges in already registered worktrees, including worktrees created by an app using an absolute Git path. Git index entries identify likely duplicates. The kernel compares the actual bytes before sharing. Each repository gets a resumable budget of two changed indexes, 2,048 candidate files and 128 MiB per run. Run `./strata.py maintain` for an immediate pass. [Btrfs deduplication](https://btrfs.readthedocs.io/en/latest/Deduplication.html)

**macOS.** Enable the checkout adapter in your Bash or Zsh login environment. A LaunchAgent maintains a private seed for eligible checkouts. New Git processes that inherit this PATH can clone a prepared tree. On Linux this adapter is optional.

```sh
./strata.py enable-shell
./strata.py warm
```

Open a new terminal or relaunch the app normally to pick up PATH. For other launchers, prepend `$HOME/.local/share/strata-worktrees/bin` to their environment. From the new shell, `command -v git` shows the adapter. Continue using `git worktree add`, `status`, `move` and `remove` normally.

## Automatic enrollment

```sh
./strata.py watch "$HOME/Projects"
# For T3, also watch its existing directory of linked worktrees.
./strata.py watch "$HOME/.t3/worktrees"
./strata.py status
```

Watch only roots containing repositories you trust. The adapter enrolls on an eligible Git invocation when both the invoking directory and the common Git directory are trusted. The Linux timer also looks for existing linked worktrees near the top of watched directories. Use `register` for deeper layouts or a repository stored elsewhere. `unwatch` stops discovery under a root. `unregister /path/to/repo` excludes an enrolled repository until you explicitly register it again.

## Compatibility

- Git owns the branches, refs, index and worktree registration. Each checkout has independently writable files. A cache miss calls the user's Git.
- On the seeded creation path, the commit, checkout settings, native Git and storage must match. An ordinary post-checkout hook in the default hooks directory runs after publication, with Git-compatible arguments, output and exit status. External checkout filters, index or ref hooks, custom hook paths, sparse checkouts, conditional Git configuration, and certain permission or ACL settings use stock Git. New-branch creation with `-b`, implicit branch names and unsupported command forms also use stock Git. A gitlink starts as an empty submodule directory. Recursive submodule checkouts stay with Git. The Linux background worker can still share matching tracked bytes.
- APFS sharing applies to new eligible worktrees created through the adapter. An app calling Git by absolute path bypasses this step. Existing APFS worktrees continue to work normally.
- The private index starts with unverified file stats. Git can read file contents on first status. A caller that disables optional index writes can pay that cost again. Timing through packaged T3 depends on the file mix and platform.
- Ignored build outputs, untracked dependencies and separate clones are outside this version's scope. The seed cache keeps up to four previously prepared trees per repository. An individual repository with few worktrees can use more space after warming.
- Set `STRATA_BYPASS=1` for a command to force native checkout. If an interruption during publication reports a recovery path, inspect `git worktree list --porcelain` and the named staging directory. For an already published worktree with a stale path, use `git worktree repair /path/to/worktree`. [Git worktree manual](https://git-scm.com/docs/git-worktree)

## Remove

```sh
./strata.py clear-seeds     # Optional. Releases private checkout seeds.
./strata.py uninstall      # Removes the user service, commands and managed shell block.
```

Existing worktrees remain usable. Repository settings and the background worker's local index remain in `~/.local/share/strata-worktrees`. Set `STRATA_HOME` before installation to choose another private state directory. Re-run `install` from an updated checkout to upgrade.

[MIT license](LICENSE)
