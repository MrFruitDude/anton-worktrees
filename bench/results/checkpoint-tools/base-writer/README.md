# Released archive writer for Linux checkpoints

`anton-archive 0.1.0-alpha.2` can create the V5 base for `anton-checkpoint-tools 0.1.0-alpha.1` with `create-indexed`. The writer and checkpoint tools were installed from their exact release tags.

Start with quiescent worktrees. The inventory’s `groups` array uses one group per worktree in the order you want the archive to assign `tree-00`, `tree-01`, and so on. Set each group’s `root` to the worktree root. Its `files` map keys must include `target/`, for example `target/release/deps/libfixture0-HASH.rlib`. Each value supplies the actual `bytes` and lowercase `sha256`. The [smoke runner](verify.py) builds and inventories this exact layout.

```sh
anton-archive create-indexed inventory.json base.anton
anton-archive check base.anton
anton-checkpoint verify-base base.anton
```

To retain the supported base metadata, pass the same inventory and archive to the capture tool as the owning account, then pass `--base-metadata base-metadata` to the checkpoint mount.

```sh
python3 -B bench/cargo-outputs/mixed/chunks/metadata/capture.py \
  --inventory inventory.json --archive base.anton \
  --sidecar base-metadata --summary metadata-summary.json
```

With the base snapshot verified, create an empty sidecar and start the checkpoint mount in a private namespace.

```sh
mkdir layers lower
printf '[]\n' > no-edits.json
anton-checkpoint pack-metadata base.anton layers no-edits.json initial.side
anton-checkpoint-mount base.anton initial.side lower metrics.sock \
  --no-open --base-metadata base-metadata
```

The metadata prototype expects caller-owned, single-link Cargo artifacts within its [supported projection](../../../cargo-outputs/mixed/chunks/metadata/README.md). The fixture removed redundant Cargo hardlink aliases from its disposable build outputs so each selected `deps` file had one link. It selected only the four eligible `.rlib` files per worktree.

Supplying the `target` directories directly to plain `anton-archive create` makes paths such as `tree-00/release/deps/…`. The checkpoint reader can decode that V5 archive, but OverlayFS expects a lower at `tree-00/target`. Base metadata capture also checks that the archive’s paths, sizes and hashes exactly match the indexed projection.

The indexed run produced an `ANTLAB05` archive with donor depth two. Both readers verified all eight Cargo artifacts. After the first mount, the test grew a 332,536-byte file to 398,072 bytes using content from the second worktree. The V5 sidecar stored the peer reference and edited attributes. The fresh mount verified all eight files with empty uppers, including the edited file’s mode and nanosecond mtime. The original native build output remained intact.

## Reproduce

From the repository root, use Linux with Git, Cargo, rustc, a C compiler, Python 3.11+, tar, util-linux, FUSE and OverlayFS. Use disposable scratch that supports OverlayFS. The offline builds require the locked dependencies in Cargo’s cache. The runner exports `archive-v0.1.0-alpha.2` and `checkpoint-v0.1.0-alpha.1` into scratch, installs both in a private root, and builds native Cargo outputs in two detached Git worktrees. Mounts run inside a private user, mount and network namespace.

```sh
python3 -B bench/results/checkpoint-tools/base-writer/verify.py \
  --scratch "$SCRATCH" --output "$RESULT"
```

[Raw Linux result](linux-result.json)
