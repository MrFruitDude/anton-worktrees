# Checkpoint bundle smoke test

Use the unpacked bundle’s binaries directly. Set `BIN` to the absolute directory containing the extracted executables. This workflow uses the bundled archive writer and Rust metadata capture.

Provide a JSON inventory with one group per quiescent worktree. Each group has a `root` and a `files` map of worktree-relative paths to their exact `bytes` and `sha256`. Keep `target/` in those paths, order the groups as `TREE_00`, `TREE_01`, and pass those same roots to metadata capture. The selected files must meet the [metadata capture policy](../../../cargo-outputs/mixed/chunks/metadata/README.md).

```sh
"$BIN/anton-archive" create-indexed inventory.json base.anton
"$BIN/anton-checkpoint" verify-base base.anton
"$BIN/anton-checkpoint" capture-base-metadata base.anton base-metadata "$TREE_00" "$TREE_01"
mkdir layers lower
printf '[]\n' > empty.json
"$BIN/anton-checkpoint" pack-metadata base.anton layers empty.json empty.side
unshare -Urnm --propagation private -- "$BIN/anton-checkpoint-mount" \
  base.anton empty.side lower metrics.sock --no-open --base-metadata base-metadata
```

The last command serves a read-only lower in a private mount namespace. To attach overlays, start the daemon and attach them from within the same namespace, using `lower/tree-00/target` and `lower/tree-01/target` with distinct upper and work directories. The smoke runner performs that lifecycle and cleans up its mounts.

## Run on an unpacked bundle

The runner uses Python 3.11+, Git, util-linux, Linux user namespaces, FUSE and OverlayFS. It generates a small synthetic inventory and fixture. The writer, metadata capture, checkpoint pack and mount steps invoke the unpacked binaries.

```sh
python3 -B verify.py --bin-dir "$BIN" --scratch "$SCRATCH" --output "$RESULT"
```

The candidate run captured all four files and eight directories across two private Git worktrees. It checked hashes, permission modes, mapped ownership, nanosecond mtimes and empty extended attributes. One byte written through the first overlay survived reopen. The second worktree, archive and original native files kept their bytes. The fixture selected no depth-two donor chunks, so the writer emitted `ANTLAB03`. The [released V5 archive smoke](../base-writer/README.md) covers a depth-two base. [Candidate measurements and binary hashes](linux-candidate.json)

The public alpha.2 release job unpacked and mounted the binaries on native ARM64 and x86-64 Linux. Both downloaded archives matched their published SHA-256. On x86-64 the tagged demo and the separate initial and reopened worktree smoke both passed. The tagged demo needs a short scratch pathname for its Unix socket. The main-branch runner now binds the socket relative to its private directory and also passed with a scratch pathname over 108 bytes. [Download receipt and independent file checks](downloaded-alpha2.json)
