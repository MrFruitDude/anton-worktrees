# Opt-in read sessions for an immutable Linux mount

Run the supervisor from the ordinary Git worktree, with the matching read-only FUSE lower already mounted. Pass the lower's `tree-NN/target` path. The command runs in the same directory with the supplied arguments and inherited standard streams.

```sh
anton-read-session --study "$WORKING_SET_HELPER" "$PRIVATE_PROFILE_DIR" \
  "$IMMUTABLE_GENERATION" "$LOWER_TREE_TARGET" -- \
  rustc consumer.rs --edition=2021 --extern "zerocopy=$ZC" -L "dependency=$(dirname "$ZC")" -o consumer
```

Build this crate with `cargo build --locked --release`. Build the parent [working-set helper](../Cargo.toml) with its own manifest. Omit `--study` when `anton-working-set-study` is installed alongside the supervisor. The supervisor and helper are Rust binaries. Python is used only by the verification harness.

## First use and reuse

On a cache miss the supervisor runs the command first. After a successful exit, it scans resident pages in the supplied FUSE projection and publishes a nonempty profile atomically. On a cache hit it validates and prewarms the saved ranges with readahead suppressed, then runs the command. A successful replay retains the existing profile. The generation token is caller supplied and must identify the immutable archive, checkpoint and workload expected to share the same profile. Use a new token when these inputs change. The token accepts up to 128 ASCII letters, digits, dots, underscores and hyphens and starts with a letter or digit. Each tree has its own file within the cache.

The cache directory is owned by the calling user with mode `0700`. The supervisor creates the final directory if its parent already exists. It opens the projection and cache paths without following symlinks and accepts only bounded, owner-matched `0600` regular profile files with a single link. It publishes a validated temporary file without clobbering an existing profile. An unwanted or invalid entry can be removed from the private cache between sessions. The supervisor bypasses unavailable or invalid cache inputs and missing helpers. Set `ANTON_READ_SESSION_TRACE=1` for phase timings and bypass reasons on stderr.

The scan is limited to 4,096 files up to 256 MiB each, with at most 32 MiB of selected ranges and a 1 MiB serialized profile. Run against a private, quiescent mount controlled by the caller for the entire session. The supervisor requires Linux with `openat2`; cache setup is bypassed where path validation fails. The prewarm and scan are synchronous and may wait on the FUSE daemon. Use the existing mount lifecycle to recover a stalled mount.

The command's numeric exit status is preserved. An absent command returns 127 and a non-executable command returns 126. On Linux with working pidfds, directed HUP, INT, QUIT and TERM signals are forwarded to the active child. A child terminated by a signal yields the same signal status for the supervisor. Terminal job-control signals still reach the existing process group. The supervisor leaves that group intact and does not manage a separate descendant process tree.

## Native result

The lab used the real two-hop Cargo archive, an empty checkpoint, 12 private OverlayFS worktrees and Rust 1.99.1. The first instrumented invocation learned 1,440 pages in a 762-byte profile. A second independent mount prewarmed exactly 5,895,234 bytes in 49 FUSE requests. The compiler then issued zero FUSE data reads. The first compiler issued 51 reads for the same total payload. The learning scan read zero FUSE payload bytes.

A separate pair invoked rustc directly, without the measurement child that records FUSE phase boundaries.

| Direct rustc phase | First session | Repeat session |
| --- | ---: | ---: |
| Cache lookup and optional prewarm | 0.17 ms | 20.10 ms |
| Compiler | 95.46 ms | 63.05 ms |
| Learn and publish | 26.82 ms | Profile retained |
| Supervisor wall time | 124.21 ms | 84.26 ms |
| Total FUSE payload | 5,895,234 B | 5,895,234 B |

Both executables had the same hash and printed `98`. No native upper files were created and all mounts closed. These are individual observations on fresh FUSE mounts with no backing-device cache flush. See the [counterbalanced prewarm study](../README.md) for the effect of prewarm when timing repeated comparable arms.

Two simultaneous first sessions produced one complete profile and left no temporary file. Eight invalid-cache controls preserved exit 29 and issued zero FUSE reads. A failed command created no profile. Native fallback preserved cwd, literal argv and exit 37. SIGTERM directed at the supervisor reached the child and returned as signal 15.

[Raw results](result.json) · [Verification runner](verify.py)
