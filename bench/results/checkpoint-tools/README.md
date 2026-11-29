# Linux checkpoint tools source install

The locked, offline source install of `anton-checkpoint-tools 0.1.0-alpha.1` produced all five expected binaries in a fresh private root.

| Installed command | Check |
|---|---|
| `anton-checkpoint` | Verified archive and packed a checkpoint with peer references, a novel resize and metadata |
| `anton-checkpoint-mount` | Mounted the archive and checkpoint and reopened two Git worktrees |
| `anton-working-set-study` | Learned Rust library pages and prewarmed a fresh mount |
| `anton-read-session` | Found its adjacent installed helper, learned and reused a profile, and ran a native command with a non-FUSE target |
| `anton-pin` | Staged two verified pins in a fresh generation and exposed them through ordinary overlay paths |

The public synthetic demo compiled and ran a real Rust consumer. The repeated compiler invocation after prewarm issued zero additional FUSE payload reads and yielded the same executable. The installed read supervisor independently learned and reused a profile across fresh mounts. Its native fallback preserved the command’s literal arguments, working directory and exit code 37.

The archive packer is a separate fixture-building input. The checkpoint tools came from the private install root and the harness left the caller’s PATH and shell profiles alone. The run used ext4 for the mounted demo and staged pins. [Btrfs pin qualification](../../cargo-outputs/mixed/chunks/hot-capacity/pin/README.md)

## Reproduce

Run from the repository root with Linux, Git, Python 3.11+, Cargo and rustc, a C compiler, patch, util-linux, unprivileged FUSE and OverlayFS. Provide a disposable writable scratch root that supports OverlayFS. Cargo’s cache must contain the locked dependencies. The harness also accepts `--base-packer "$TWO_HOP_PACKER"` to use an already built fixture packer.

```sh
python3 -B bench/results/checkpoint-tools/verify.py \
  --scratch "$SCRATCH" --output "$RESULT"
```

On a host without `/dev/fuse` or unprivileged namespaces, the runner still verifies the installed archive reader and the real native command fallback, and records the mounted checks as skipped.

[Raw package receipt, binary hashes and smoke results](linux-source-install.json)

The public alpha.1 x86-64 bundle passed the two-worktree demo after download. Both published architecture archives matched their checksums. [Download receipt and package contents](downloaded-alpha1.json)
