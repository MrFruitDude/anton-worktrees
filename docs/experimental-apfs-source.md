# Source sharing on APFS

The alpha.3 package compares eligible tracked files in a registered source checkout with a private seed created by Git. Equal files can share the source’s physical data. Both remain ordinary, independently writable files. The launchd worker prepares the seed in the background. Applications that invoke the installed Git adapter can then create worktrees from it.

In a cold-start 40-worktree comparison on Homebrew Git, source sharing used 434.43 MB versus 550.07 MB for exact-only Anton. Each route had one miss and 39 repeat hits. Preparing the seed took 10.01 seconds with sharing and 2.22 seconds without it. Benchmarks measure retained volume use after remount and include the source, Git metadata, cache and worktrees. [Matched results](https://github.com/MrFruitDude/anton-worktrees/tree/main/bench/results/apfs-source-rc4/strict-provenance)

Install the downloaded preview and use the standard commands for a repository on an ownership-enabled APFS volume.

```sh
./anton-worktrees install
"$HOME/.local/bin/anton-worktrees" register "$REPO"
"$HOME/.local/bin/anton-worktrees" enable-shell
```

Start a fresh shell or launch the creating application with the installed Git adapter on its PATH. `anton-worktrees warm` prepares an eligible repository immediately. The [native installation guide](native-install.md) explains trusted directory discovery, application PATH and removal.

Git supplies the reference checkout. The Rust worker requires byte equality, matching ownership and supported metadata. It can preserve an identical existing Apple provenance attribute across source, reference, clone and final inode. Unexpected or unreadable attributes, ACLs or special files skip source sharing. Unsupported checkout settings use ordinary Git. Source sharing affects private seed preparation. The packaged T3 app's own cache follows its existing code path.

Install the standard RC4 package in the same home to return to its exact-only seed builder. Both packages support clearing private seeds using `anton-worktrees clear-seeds`. Current worktrees keep their contents and Git registration.
