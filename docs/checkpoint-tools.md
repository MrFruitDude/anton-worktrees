# Linux checkpoint tools

This research kit lets a Linux application reopen selected Cargo build artifacts through a read-only archive and private writable OverlayFS layers. Ordinary Git continues to own the worktree. Switching an existing layer requires a maintenance window with closed files. The installed Anton Worktrees service has its own release and runs independently.

## Install

Download the archive for your Linux architecture and its adjacent SHA-256 file. From the download directory, run the following with your archive name. The tools can run from that directory. Keep the five executables together. [Checkpoint kit release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.1)

```sh
file=anton-checkpoint-tools-x86_64-unknown-linux-gnu.tar.gz
sha256sum -c "$file.sha256"
mkdir -p anton-checkpoint-tools
tar -xzf "$file" -C anton-checkpoint-tools
```

Building from a source checkout requires a Rust toolchain and a C compiler.

```sh
cargo install --locked --path crates/anton-checkpoint-tools
```

## Try it on two worktrees

From the repository checkout, run the command below. The demo uses a temporary archive, two native Git worktrees and a real Rust compiler. It requires Linux FUSE, OverlayFS and unprivileged user and mount namespaces. It checks independently writable files, restored modes and modification times, and whether a repeat compiler invocation needs any payload from FUSE. [Demo and requirements](../bench/cargo-outputs/mixed/chunks/demo/README.md)

```sh
sh bench/cargo-outputs/mixed/chunks/demo/run.sh
```

## Integration

| Command | Role |
|---|---|
| `anton-checkpoint` | Verify a base archive, capture selected changes from detached writable layers, or restore file contents into a fresh directory. |
| `anton-checkpoint-mount` | Mount an immutable archive plus checkpoint. An optional base metadata file supplies modes and modification times for unchanged entries. |
| `anton-pin` | Prepare a new set of private writable layers with selected, verified files kept native. Identical pins can share Btrfs extents while remaining independently writable. |
| `anton-read-session` | Run a command in the current worktree, learn resident pages after a successful first run and prime them on a repeat of that immutable generation. |
| `anton-working-set-study` | Scan or prime selected pages. The session command discovers this helper next to its executable. |

The calling application supplies a generation identifier tied to the immutable inputs, the matching mounted target directory and a private profile directory. A profile records page ranges; its contents can reveal file names. Warm pages use memory and can be evicted. On unsupported mounts the session runs the command normally. [Session contract and example](../bench/cargo-outputs/mixed/chunks/working-set/session/README.md) · [Pin manifest and limits](../bench/cargo-outputs/mixed/chunks/hot-capacity/pin/README.md)

The supported file projection consists of caller-owned regular build artifacts with ordinary modes and empty xattr lists. Preserve native layers for other metadata and namespace changes. The Linux kernel, the mounted filesystem and the receiving application determine the observable behavior of open descriptors, mappings and directory metadata. [Measured compatibility](../bench/cargo-outputs/mixed/chunks/base-edit-metadata/README.md) · [Handoff tests](../bench/cargo-outputs/mixed/chunks/handoff/README.md)
