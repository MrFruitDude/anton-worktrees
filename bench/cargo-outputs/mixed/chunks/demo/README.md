# Try the two-hop checkpoint workflow on Linux

From this directory, run:

```sh
sh run.sh
```

You need Linux with /dev/fuse, OverlayFS and unprivileged user and mount namespaces, a Rust toolchain and C compiler, Python 3.11+, Git, patch, and util-linux. Cargo may fetch locked dependencies on the first build. Set TMPDIR to a disposable filesystem that supports OverlayFS writable layers if the default /var/tmp is unsuitable.

The demo builds the existing prototype tools, generates a tiny two-hop archive and creates two private Git worktrees. It edits one byte, grows one output to match another archived file and shrinks another to new bytes. It closes the files, unmounts the overlays and stops the lower daemon before taking the checkpoint. It then reopens both original worktree paths with empty writable uppers and verifies file hashes, Git status and a second edit isolated to one upper. All mounts and build outputs are temporary. The workload runs in private user, mount and network namespaces.

The fixture is synthetic. Every path, file length and hash is checked after reopening. Edited files also recover their ordinary mode, owner, group and nanosecond modification time. The untouched base still supplies synthetic metadata. Only the two disposable worktrees are mounted.
