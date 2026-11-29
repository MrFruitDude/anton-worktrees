# Try the two-hop checkpoint workflow on Linux

From this directory, run:

```sh
sh run.sh
```

You need Linux with /dev/fuse, OverlayFS and unprivileged user and mount namespaces, a Rust toolchain and C compiler, Python 3.11+, Git, patch, and util-linux. Cargo may fetch locked dependencies on the first build. Set TMPDIR to a disposable filesystem that supports OverlayFS writable layers if the default /var/tmp is unsuitable.

The demo builds the existing prototype tools, generates a tiny two-hop archive and creates two private Git worktrees. It changes one byte, closes the file, unmounts the overlays and stops the lower daemon before taking the checkpoint. It then reopens both original worktree paths with empty writable uppers and verifies file hashes, Git status and a second edit isolated to one upper. All mounts and build outputs are temporary. The workload runs in private user, mount and network namespaces.

This is a same-size content checkpoint demo. It uses synthetic data and checks that the workflow works through ordinary paths. It mounts only disposable worktrees.
