# Writable rollback history on Btrfs

Both systems retained latest plus two independently writable rollback views of four Git worktrees. Latest and the second rollback started in the same state. Both used the same Btrfs filesystem with `compress=zstd:3`, single-copy data and duplicated metadata, and made the same two edits to a 15,778,882-byte Zerocopy Cargo library.

With the published alpha.4 kit, Anton stored latest plus two writable rollbacks in **4.25 MiB**, 24.8% below **5.66 MiB** for native reflinks. A private rollback edit temporarily raised Anton to **9.43 MiB** and added **4 KiB** to native reflinks. After `close-next` and verified retirement, Anton returned to **4.25 MiB**.

![Scoped Btrfs allocation before the private rollback write, while dirty, and after sealing](capacity.png)

| Stable measured state | Native reflink bytes | Anton bytes |
| --- | ---: | ---: |
| Three verified views | 5,935,104 | 4,460,544 |
| After private rollback write | 5,939,200 | 9,891,840 |
| Edited rollback and replacement coexist | 5,939,200 | 9,924,608 |
| After verified retirement | 5,939,200 | 4,460,544 |

The initial transition briefly retained the two original native uppers along with the compact forks. That measured state used 15,355,904 bytes. The dirty rollback became larger than native after OverlayFS copied up the entire library. Closing the rollback wrote a new 290-byte checkpoint. The lab verified all three views before and after retiring the superseded rollback, including a fresh compile in the updated view.

The native baseline copied one file into its private subvolume and made 11 successful `cp --reflink=always` clones. The 12 artifact paths had distinct inodes. Latest used four normal Git worktrees, and the two histories retained four independently writable target trees each. Anton used the same Git worktrees with one indexed archive, base metadata, generation receipts and checksums, fresh writable layers, checkpoints and three saved compiler profiles. One fork used a readonly checkpoint hardlink and the other used a verified copy. Both systems checked the contents, mode, nanosecond mtime and ownership of all files and visible target directories. The isolated rollback edit used a 12-byte write to a padded `ar` timestamp field and changed mode and mtime. Latest, the other rollback and the sibling worktrees retained their previous state. The Rust consumer produced the same executable and printed `98` on each run.

Btrfs `filesystem du --raw -s` provides separate FIEMAP totals, exclusive bytes and set-shared bytes in the raw results. For the native three-view state, it reported 16,384 exclusive and 15,294,464 set-shared bytes. These counters describe logical extent mappings. The physical totals count each backing data extent's `disk_num_bytes` once, including its actual compressed allocation where applicable. Private subvolume tree bytes come from the Btrfs root item and count both metadata copies. Inline file data is already inside those tree blocks. Counts include Git metadata and the stored layers and caches, and exclude fixture staging, build outputs and logs outside the private subvolumes. Shared filesystem trees for checksums, backreferences, extent allocation, free space and system metadata, and unused space in reserved chunks are outside this scope. The runner measured flushed stable states. Repeats had identical unique data totals, with private tree allocation varying by one duplicated 16 KiB node.

The lab reopened and checked the replacement before deleting its own disposable superseded layers and checkpoint. Fork and close leave originals in place. The two warm-cache `close-next` runs took 305 to 597 ms wall time and 222 to 237 ms CPU time. Each recorded 27,457,059 bytes read and 3,902 bytes written through system calls. The corresponding kernel storage counters recorded zero read bytes and 659,456 to 675,840 write bytes. The runs used the host's existing caches and measured process counters, with no device-wide measurement.

[Released kit results](result.json) · [Released kit repeat](alpha4-repeat-linux.json) · [Integrated build comparison](integrated-linux.json) · [Ext4 full-copy comparison](../README.md) · [Fork checks](../fork/README.md)

## Reproduce

Use Linux with FUSE, OverlayFS, unprivileged user namespaces, Git and Btrfs scratch space where your user can make temporary subvolumes. The runner checks the Btrfs data and metadata profiles. It uses a locally available `debian:bookworm-slim` Docker image. The data and probe are mounted read-only with networking disabled. The container needs `CAP_SYS_ADMIN` for the read-only Btrfs tree-search ioctl. Build the probe as a static executable so it can run in the container.

Use the published `checkpoint-v0.1.0-alpha.4` Linux tools for all four binary arguments. Supply an inventory whose first group has a `root` and a `files` map with a single release `target/release/deps/libzerocopy-*.rlib` entry. The entry has `bytes` and `sha256` fields. The archive writer checks these fields, and `rustc` must match the compiler used to build the library. The fixture hash and exact binary hashes are in the raw results.

```sh
cc -O2 -Wall -Wextra -Werror -static measure.c -o "$PROBE"
python3 -B verify.py --writer "$KIT/anton-archive" --packer "$KIT/anton-checkpoint" \
  --candidate "$KIT/anton-checkpoint" --mount "$KIT/anton-checkpoint-mount" \
  --study "$KIT/anton-working-set-study" --rustc "$(rustup which rustc)" \
  --inventory "$INVENTORY" --scratch "$BTRFS_SCRATCH" --probe "$PROBE" --output "$OUTPUT"
```
