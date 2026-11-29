# Close publication and recovery

The Linux test runs the real `anton-checkpoint close` command against disposable archives and layers. It verified both `checkpointed` and `retained` receipts by reopening the selected archive, checkpoint and writable layers through FUSE and OverlayFS.

- A mounted overlay and an independently held exclusive directory `flock` each blocked close before publication.
- A bad archive trailer, corrupt base metadata, symlink predecessor, and corrupt predecessor all blocked publication. The corrupt predecessor also blocked native retention.
- At syscall entry for the final `renameat2(RENAME_NOREPLACE)`, the private staging directory already contained the checkpoint, fresh layers and receipt. Killing close at that point left the final path absent and the original layer contents and immutable inputs intact. One hidden staging directory remained. A fresh close into the same requested name succeeded and its mounted view retained both the previous checkpoint edit and the new edit.
- Two processes with separate layer locks reached the same publication syscall for one final name. Each had a distinct checkpoint hash. The first published its candidate and the second received `EEXIST`. The winning directory inode and checkpoint hash stayed intact, and the winner reopened successfully.

The test uses `ptrace` on its own child processes and two disposable stop points on Linux x86-64. This exercises process termination before the rename, with a fixed winner for the race. The result covers active overlays visible in the test mount namespace and cooperative holders of the same layer directory lock. It leaves power loss and failures after rename, cross-namespace mount visibility, and automated cleanup of abandoned staging outside the tested scope. Hidden staging directories are unpublished and the retry ignores them.

## Reproduce

Supply a source build that includes `anton-checkpoint close` and the matching mount and archive binaries. Linux x86-64, FUSE, OverlayFS, unprivileged user namespaces, direct-child ptrace, Python 3.11+, Git and util-linux are required. Use disposable ext4 scratch. The runner builds a synthetic fixture and tears down all mounts and scratch directories.

```sh
python3 -B verify.py --bin-dir "$BIN" --scratch "$SCRATCH" --output "$RESULT"
```

[Raw result and executable hashes](linux-result.json)
