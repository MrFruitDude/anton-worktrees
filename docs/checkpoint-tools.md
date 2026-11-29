# Linux checkpoint tools

This research kit lets a Linux application reopen selected Cargo build artifacts through a read-only archive and private writable OverlayFS layers. Ordinary Git continues to own the worktree. Switching an existing layer requires a maintenance window with closed files. The installed Anton Worktrees service has its own release and runs independently.

The mounted checkpoint is suitable for build outputs whose readers close before another process rewrites them. On Linux OverlayFS, a read-only shared memory mapping opened before a file is copied into its writable layer can keep showing the old bytes. Use native storage for files requiring live mapping updates. In the tested alternative, pinning each selected file into its native writable layer before first open preserved mapping updates and hardlink identity on Btrfs and ext4. [Pinned file results](../bench/cargo-outputs/mixed/chunks/managed-close/pinned-identity/README.md) · [Archive-backed controls](../bench/cargo-outputs/mixed/chunks/managed-close/overlay-identity/README.md) · [Linux OverlayFS behavior](https://docs.kernel.org/filesystems/overlayfs.html#non-standard-behavior)

## Install

Download the bundle and its adjacent SHA-256 file from the release, or use the GitHub CLI below in an empty directory. Linux x86-64 and ARM64 packages include all six executables. [Download the Linux bundle](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.5)

```sh
file="anton-checkpoint-tools-$(uname -m)-unknown-linux-gnu.tar.gz"
gh release download checkpoint-v0.1.0-alpha.5 --repo MrFruitDude/anton-worktrees --pattern "$file*"
sha256sum -c "$file.sha256" &&
mkdir -p anton-checkpoint-tools &&
tar -xzf "$file" -C anton-checkpoint-tools
```

Building from a source checkout requires a Rust toolchain and a C compiler.

```sh
cargo install --locked --path crates/anton-checkpoint-tools
cargo install --locked --path crates/anton-archive
```

## Try it on two worktrees

From the repository checkout, run the command below. The demo uses a temporary archive, two native Git worktrees and a real Rust compiler. It requires Linux FUSE, OverlayFS and unprivileged user and mount namespaces. It checks independently writable files, restored modes and modification times, and whether a repeat compiler invocation needs any payload from FUSE. [Demo and requirements](../bench/cargo-outputs/mixed/chunks/demo/README.md)

```sh
ANTON_CHECKPOINT_BIN="$PWD/anton-checkpoint-tools" sh bench/cargo-outputs/mixed/chunks/demo/run.sh
```

Use the repository checkout at the matching release tag. The downloaded bundle supplies the archive writer as well as the checkpoint tools. With a Cargo source installation, set `ANTON_CHECKPOINT_BIN` to the installation’s `bin` directory. The demo also supports a source-only run with this variable unset.

## Integration

### Close and reopen a writable session

An application that owns its mount namespace can run these commands after a worktree session closes. Stop new writers and normally unmount every overlay and the lower in all managed namespaces. Use the same user mapping for each close and reopen. On the first close, pass the immutable archive, the checkpoint used for that session, the detached layers directory, and a new generation directory.

```sh
anton-checkpoint close "$base" "$checkpoint" "$layers" "$next" --base-metadata "$metadata"
anton-checkpoint-mount --generation "$next" "$empty_lower" "$socket"
```

The mount command serves the read-only lower in the foreground and holds the writable layers for one mount owner. The caller attaches its overlay for each tree with the layers named in `$next/reopen.json`. Use the same tree ordinals and mount options as before. Initialize each first upper root with its lower target's mode and exact mtime. The kernel exposes that upper root at the worktree path.

For a recurring stop hook, use a private store. In this example `$next` above is `$store/first`, with `$store` created by `mkdir -m 700`. Initialize its pointer once.

```sh
ln -s first "$store/current"
anton-checkpoint-mount --generation "$store/current" "$empty_lower" "$socket"
```

After the app has detached its mounts, its stop hook can run `anton-checkpoint advance "$store"`. The next start uses the same `$store/current` path. A new generation becomes current through an atomic rename after its receipt and checkpoint are durably published. The systemd example runs this step from a user service after a clean shutdown. [Stop hook and restart test](../bench/cargo-outputs/mixed/chunks/managed-close/systemd/README.md) An unchanged or retained result keeps the current pointer. For callers that already manage their own pointer, `anton-checkpoint close-next "$next" "$later"` publishes a separate generation in a new directory.

| Receipt outcome | What to reopen |
|---|---|
| `checkpointed` | The combined checkpoint retains earlier edits and folds in the latest file changes. Fresh writable layers accept the next edits. |
| `retained` | The original checkpoint and native layers retain additions, removals, renames, or attributes the format cannot encode. |
| `unchanged` | The session had no copied-up files to compact. The receipt reuses its inputs. |

Keep the input generations until the application has drained every client and retired them. Retained generations continue to occupy space. A busy lock, damaged input or existing output name stops publication. A process killed before publication may leave a hidden staging directory. The previous generation can reopen and the same unused output name can be retried. A cooperative lock covers clients using the generation mount command. Manual mounts and external processes still require coordination. [Native fallback](../bench/cargo-outputs/mixed/chunks/managed-close/native-fallback/README.md) · [Crash and concurrency tests](../bench/cargo-outputs/mixed/chunks/managed-close/recovery/README.md)

Automatic compaction checks ordinary dense ext4 and Btrfs upper files. Sparse files, inode policies such as `nodump`, and unknown backing filesystems stay in the native layer. Use an ext4 or Btrfs `TMPDIR` for the native Cargo test fixtures.

### Idle sessions

After a verified close, a receipt can record the archive identity and the attributes of its writable roots. When those roots are empty, `advance` can verify the small sidecars and root state and keep the current generation without reading the archive payload. It holds both the store and layer locks. Receipts from alpha.3 and archives whose identity changed take the full verification path. Mounting still verifies the complete archive. A changed file also takes the normal capture path. [Measured idle closes](../bench/cargo-outputs/mixed/chunks/managed-close/idle/README.md)

### Mounting a sealed base archive

On a Linux filesystem that supports fs-verity, the optional `--verity-fast` mount can verify a previously sealed base without scanning all its data again. The first full close records the kernel's SHA-256 fs-verity digest together with the ordinary SHA-256 of the archive bytes. On reopen, the mount checks that pair and the file identity, then gives the same open file to the archive reader. Older receipts and unsealed or replaced archives take the existing full scan. Each checkpoint and metadata sidecar still gets verified.

Use the Linux `fsverity` utility only on a **new, app-owned base archive** that is intended to stay read-only. Enabling it makes that file permanently read-only. Do this before the first full `close`. The data files in the worktrees retain their writable layers. The second line below applies when reopening the resulting generation.

```sh
fsverity enable --hash-alg=sha256 "$new_base"
anton-checkpoint-mount --generation "$store/current" "$empty_lower" "$socket" --verity-fast
```

The kernel checks file pages as they are read. Media corruption in an unread archive page can therefore surface later than with the default full scan. Sealing also consumes space for the hash tree. In the measured 77.83 MB fixture, mounting became faster while the first cold 4 KiB read took longer. [Kernel fs-verity documentation](https://docs.kernel.org/filesystems/fsverity.html) · [Mount and first-read measurements](../bench/cargo-outputs/mixed/chunks/managed-close/verified-mount/README.md)

### Keep an independently writable rollback

After a supported close, fork the clean generation before starting the next app session.

```sh
anton-checkpoint fork "$store/current" "$store/rollback-1"
anton-checkpoint-mount --generation "$store/rollback-1" "$rollback_lower" "$rollback_socket"
```

The fork has its own writable layers and a verified local checkpoint file. It shares the immutable base archive and optional base metadata, which the app must keep. A copy-up in the rollback is private. A busy or dirty generation must finish its normal close first. The fork leaves every original input in place. A caller retiring a native predecessor must own its lifecycle and first verify the replacement. [Measured space with two rollback views](../bench/cargo-outputs/mixed/chunks/managed-close/compact-history/README.md)

### Commands

| Command | Role |
|---|---|
| `anton-archive` | Create and verify the read-only base archive from a selected Cargo inventory. |
| `anton-checkpoint` | Capture original modes and modification times, verify a base archive, discover changes at close, or restore file contents into a fresh directory. |
| `anton-checkpoint-mount` | Mount an immutable archive plus checkpoint. An optional base metadata file supplies modes and modification times for unchanged entries. |
| `anton-pin` | Prepare a new set of private writable layers with selected, verified files kept native. Identical pins can share Btrfs extents while remaining independently writable. |
| `anton-read-session` | Run a command in the current worktree, learn resident pages after a successful first run and prime them on a repeat of that immutable generation. |
| `anton-working-set-study` | Scan or prime selected pages. The session command discovers this helper next to its executable. |

The calling application supplies a generation identifier tied to the immutable inputs, the matching mounted target directory and a private profile directory. A profile records page ranges; its contents can reveal file names. Warm pages use memory and can be evicted. On unsupported mounts the session runs the command normally. [Session contract and example](../bench/cargo-outputs/mixed/chunks/working-set/session/README.md) · [Pin manifest and limits](../bench/cargo-outputs/mixed/chunks/hot-capacity/pin/README.md)

The supported file projection consists of caller-owned regular build artifacts with ordinary modes and empty xattr lists. Preserve native layers for other metadata and namespace changes. The Linux kernel, the mounted filesystem and the receiving application determine the observable behavior of open descriptors, mappings and directory metadata. [Measured compatibility](../bench/cargo-outputs/mixed/chunks/base-edit-metadata/README.md) · [Handoff tests](../bench/cargo-outputs/mixed/chunks/handoff/README.md)


## Prepare a base with the bundle

Use `anton-archive create-indexed` with the worktree roots and selected `target/…` paths. That preserves the path the compiler will open. With the source trees quiescent, run `anton-checkpoint capture-base-metadata BASE NEW_METADATA TREE [TREE ...]` in the source account, in the same tree order as the inventory. It verifies file bytes against the archive, rejects unsupported attributes and writes a new sidecar outside the source roots. To initialize a checkpoint without a change list, run `anton-checkpoint pack-auto BASE EMPTY_LAYER_DIRECTORY NEW_CHECKPOINT --base-metadata METADATA` in the owning mount namespace. [Copyable bundle-only recipe](../bench/results/checkpoint-tools/bundled/README.md)

Use `warm-missing` when repeated consumers are expected to have populated the kernel page cache. On the measured fully resident workload it skipped 49 userspace reads. The cold and partly resident workload took longer to prime with that option. A service running in the mount owner's namespace can prime independently, though racing a compiler increased FUSE traffic in both measured runs. [Working-set measurements](../bench/cargo-outputs/mixed/chunks/working-set/resident/README.md) · [Systemd integration experiment](../bench/cargo-outputs/mixed/chunks/t3-compiler/background/README.md)

For several worktrees reading the same dependency, `anton-checkpoint-mount … --block-cache` can reuse decoded archive blocks across distinct files. The mount keeps up to 8 MiB of charged entries, capped at 1,024 blocks. Decoder scratch, kernel cache and allocator overhead are separate. `--decode-stats` adds counters to the private telemetry socket. The default mount serves data on demand. [Four-worktree T3 measurements](../bench/cargo-outputs/mixed/chunks/t3-compiler/block-cache/README.md)
