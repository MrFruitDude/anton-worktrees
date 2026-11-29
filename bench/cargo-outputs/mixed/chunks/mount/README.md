# Read-only POSIX mount for the bounded-delta archive

The Rust FUSE prototype mounted a 19,156,339-byte ANTLAB03 archive containing 64 real Cargo artifacts from four Anton worktree groups. The fixture held 276,828,480 logical bytes and exercised 3,969 delta chunks. The build extracts the archive types and actual decoder directly from the adjacent bounded-delta prototype. It pins the same Zstandard 1.5.7 library.

The trial ran on Linux 7.2.15 in a disposable user, mount and network namespace. Both native copies and packed backing file lived on host ext4. Each timing measured 512 verified 4 KiB random `open` + `pread` + `close` calls across every fixture path, then repeated the same sequence with fresh file descriptors. Cache eviction for the backing files was advisory. A fresh FUSE mount and server counters established that its pages started unpopulated.

| Path | First p50 / p95 | Warm p50 / p95 | Warm FUSE OPEN / READ |
| --- | ---: | ---: | ---: |
| Native, explicit-open run | 176.19 / 290.97 μs | 10.73 / 11.24 μs | |
| FUSE, explicit OPEN | 183.24 / 687.14 μs | 21.36 / 23.85 μs | 512 / 0 |
| Native, zero-message run | 286.47 / 1,444.94 μs | 10.05 / 11.20 μs | |
| FUSE, zero-message OPEN | 203.85 / 1,305.57 μs | 12.56 / 13.77 μs | 0 / 0 |

Both fresh mounts sent 483 FUSE READ requests and decoded 3,992,930 bytes on the first pass. Explicit OPEN sent 512 FUSE OPEN messages. With `FUSE_NO_OPEN_SUPPORT` negotiated, the server returned `ENOSYS` on its one initial read-only OPEN, and Linux kept handling reopens and warm page-cache reads. Warm median latency fell from 21.36 to 12.56 μs in this ablation, compared with 10.05 μs native in the zero-message run. First-read times varied across the two runs. [Linux FUSE file implementation](https://github.com/torvalds/linux/blob/master/fs/fuse/file.c)

Both modes passed directory traversal, invalid parent path rejection, seek and EOF, and full streaming and mmap SHA-256 checks on all 64 files. The kernel returned `EROFS` when opening for write, read-write, truncation or creation. GNU `ar` listed and extracted a member directly from a mounted rlib. Matching rustc 1.99.1 linked and executed a small zerocopy consumer with the mounted rlib and with its native copy.

Two native overlayfs mounts layered independent writable upper directories over the read-only archive. A write copied one file up in the first overlay and preserved the lower and second overlay hashes. Git staged the changed artifact in a deliberately fresh repository inside the first overlay. This test did not mount or replace a live checkout.

After forced server exit, an uncached read on a preopened FD failed with `EIO` and close returned `ENOTCONN` in both modes. Already-open cached bytes survived in both. A fresh reopen of the already-cached path returned `ENOTCONN` with explicit OPEN and served the existing cached page in zero-message mode. Both disconnected mounts unmounted explicitly. Cold reads still require a live server.

The prototype presents immutable regular files and directories with synthetic ownership, modes and timestamps. It uses one decoder and has no eviction policy beyond the kernel page cache. The fixture establishes format readability, copy-up isolation and a same-host read comparison. Concurrency, full worktree metadata and T3 integration remain untested.

## Reproduce

Build both binaries from this checkout. Select a disposable directory for the fixture, and supply a local inventory with real worktree roots captured by [the mixed inventory script](../../inventory.py). Choose `--groups` to select worktree ordinals. The recorded fixture used 0, 1, 5 and 10. A matching `rustc` is required for the consumer link probe, and can be selected through `RUSTC`.

```sh
cargo build --locked --release
cargo build --locked --release --manifest-path ../delta/Cargo.toml
python3 stage.py --inventory "$INVENTORY" \
  --packer ../delta/target/release/anton-chunk-study \
  --scratch "$FIXTURE" --output "$FIXTURE/fixture.json"
sh run.sh "$FIXTURE" "$OUTPUT"
```

Both modes use the same current binary. The stored ablation used the original explicit-open binary and the new zero-message build. Each mode runs in a fresh private namespace. Linux must expose `/dev/fuse` and permit unprivileged user and mount namespaces. The overlay check also requires kernel overlayfs. For a generated-fixture smoke test without a local worktree corpus, run `python3 smoke.py --packer ../delta/target/release/anton-chunk-study --output "$OUTPUT"`.

[Fixture](fixture.json) · [Original proof](result.json) · [Explicit-open ablation](baseline-ablation.json) · [Zero-message ablation](no-open-ablation.json) · [Checkout verification](checkout-smoke.json) · [Rust mount](src/main.rs) · [Decoder extraction](build.rs)
