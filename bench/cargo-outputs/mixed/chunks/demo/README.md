# Try the two-hop checkpoint workflow on Linux

From this directory, run:

```sh
sh run.sh
```

You need Linux with /dev/fuse, OverlayFS and unprivileged user and mount namespaces, a Rust toolchain and C compiler, Python 3.11+, Git, patch, and util-linux. Cargo may fetch locked dependencies on the first build. Set TMPDIR to a disposable filesystem that supports OverlayFS writable layers if the default /var/tmp is unsuitable.

To test previously installed or downloaded tools, set `ANTON_CHECKPOINT_BIN` to the directory containing the five [Linux kit executables](../../../../../docs/checkpoint-tools.md). The demo then compiles only the fixture packer and its Rust library.

The demo builds the prototype tools, generates a two-hop archive and creates two private Git worktrees. It edits one byte, grows one output to match another archived file, shrinks another to new bytes and touches a fourth file without changing its contents. It closes the files, unmounts the overlays and stops the lower daemon before taking the checkpoint. It then reopens both original worktree paths with empty writable uppers and verifies file hashes, Git status and a second edit isolated to one upper. All mounts and build outputs are temporary. The workload runs in private user, mount and network namespaces.

The fixture is synthetic. The demo captures the base metadata in the owning account before entering the mount namespace. After reopening, it compares every file’s contents, ordinary mode, owner, group and exact modification time. It also checks projected directory modes and modification times. The checkpoint mount uses `--base-metadata FILE` to restore these attributes for unchanged entries. Edits use the attributes from their checkpoint. Both sidecars bind to the digest of the same immutable archive. [Metadata format and scope](../metadata/README.md)

The demo also builds an actual Rust library from generated input. It compiles and runs a consumer from one worktree, learns the resident library pages, and primes those ranges on a fresh mount. It checks the executable hash and output again and requires the second compiler invocation to issue zero additional FUSE payload reads. This test runs locally with your Rust compiler and needs no private data. [Measured compiler workload](../working-set/README.md)

With the Linux checkpoint alpha.2 bundle, point `ANTON_CHECKPOINT_BIN` at the extracted directory. The demo uses its published archive writer and all checkout operations run from the downloaded executables. Only the fixture and assertions use Python. The bundled archive can choose a shallower block chain for this small input. The source-only case also exercises a two-level chain deliberately.

When running the source at the alpha.2 release tag, keep the scratch path short enough for a Linux Unix-domain socket. The default `/var/tmp` works. Current main uses a socket name relative to the private demonstration directory.
