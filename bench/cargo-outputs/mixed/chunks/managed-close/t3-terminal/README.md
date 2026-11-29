# Managed checkpoint reopen from a packaged T3 terminal

T3 compiled and ran four byte-identical executables that printed exactly `98\n`. Both edits crossed a close and receipt-driven reopen. Each generation verified the full four-file view and all four clean Git worktrees. The descriptor, cloned-namespace lease, and stale-layer identity controls all rejected their respective attempts. [Raw results and binary digests](result.json)

| T3 command | Compile and link | Command to terminal result |
| --- | ---: | ---: |
| Seed compile and edit | 66.91 ms | 238.89 ms |
| First generation compile | 67.26 ms | 151.03 ms |
| First generation sibling compile and edit | 95.62 ms | 274.08 ms |
| Second generation compile | 57.51 ms | 141.11 ms |

The first `close` took 282.46 ms and published a 183-byte checkpoint. The following `close-next` took 306.11 ms and published a 290-byte checkpoint covering both edits. Generation FUSE startup took 26.04 and 25.76 ms. Attaching the four overlays took another 7.85 and 9.28 ms. These timings describe one local sequence on x86-64 ext4.

## Method

Packaged T3 `0.1.14-nightly.20261127.5345` created four ordinary Git worktrees. A private FUSE lower supplied four copies of one 15,778,882-byte release Rust library through separate native OverlayFS targets. The controller kept the same disposable T3 profile across the session handoffs.

1. A T3 terminal compiled and ran a consumer against the first library. It then modified a valid archive member timestamp and set the file's mode and nanosecond mtime through the ordinary worktree path. The terminal closed before the controller detached the mounts and ran `close`.
2. The controller opened the first receipt using `anton-checkpoint-mount --generation`. T3 compiled against the first edited library. A separate terminal compiled and edited the sibling library, then closed.
3. After normal detachment, `close-next` published the second receipt. The controller reopened it via `--generation`. T3 compiled against the second edited library. Both edits remained visible in their intended worktrees.

The independent oracle checked bytes, exact modes and nanosecond mtimes, mapped ownership, target root attributes, named Git branches and clean status. The archive header edits left both libraries linkable. The terminal result serialized nanosecond timestamps as decimal strings to preserve exact values through JavaScript.

The controller held a real file descriptor open after the T3 terminal closed. Normal unmount returned busy. A separate cloned mount namespace detached its inherited paths locally and still could not publish a successor while the managed generation held the cooperative lease. With the mounts detached, substituting a different writable-layer directory inode caused both `--generation` and `close-next` to reject. Restoring the original inode allowed the receipt to reopen.

The controller handled the close and mount lifecycle through the CLI. The compile and file edits ran in authenticated T3 terminals over a loopback-only WebSocket. Each measured command includes the PTY write, compilation, execution, result verification, optional edit, and marker delivery. The compiler interval is measured within the shell. File verification warmed the paths before compilation. Close wall time excludes detaching the preceding mounts, and FUSE startup and OverlayFS attachment are separate samples.

## Reproduce

Use generation-aware checkpoint tools, the recorded Cargo inventory, packaged T3, and the matching Rust compiler. The runner creates and removes its own local worktrees, mounts, and T3 profile.

```sh
python3 -B verify.py --t3 "$T3" --inventory "$INVENTORY" \
  --writer "$ARCHIVE_WRITER" --packer "$CHECKPOINT_PACKER" --mount "$CHECKPOINT_MOUNT" \
  --rustc "$(rustup which rustc)" --scratch "$SCRATCH" --output result-new.json
```

The release harness also accepts `--verity-fast` on scratch storage supporting Linux fs-verity. It seals the fresh private archive, requires kernel verification on each generation reopen, and repeats the same compiler, attribute and independent-edit checks. [Published alpha.5 result](../../../../../results/checkpoint-tools/alpha5/t3.json)
