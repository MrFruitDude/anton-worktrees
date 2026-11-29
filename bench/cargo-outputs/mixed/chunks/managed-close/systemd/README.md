# Opt-in close on app stop

An app can run `anton-checkpoint advance STORE` from its own systemd user unit’s `ExecStopPost`. The app must manage its private store, worktrees and mount lifecycle. This example uses transient units and leaves the user manager’s persistent configuration alone.

| Shutdown case | Post-stop result | Next start |
|---|---|---|
| Supported Cargo file edit | `checkpointed`, then `current` advanced | New checkpoint supplied the edit through fresh writable layers |
| Native addition and symlink | `retained`, with the same `current` | Original writable layers supplied the native content |
| Another holder acquired the layer lock after detach | Advance returned a lock error and left `current` unchanged | Original layers still supplied the edit after the holder released its lock |

All three restarts launched real user services and mounted `STORE/current` through `anton-checkpoint-mount --generation`. Each verified the edited worktree, the sibling and the previous checkpoint’s content. All six transient units were collected. The held-lock control also verified that a second layer lock could not be acquired while the app’s mount was active.

## App lifecycle

Bootstrap once with a private store, a detached writable layer set and the current checkpoint. Use the app’s mount-side UID mapping and pass the existing base metadata sidecar when one is in use.

```sh
mkdir -m 700 "$STORE"
"$BIN/anton-checkpoint" close "$BASE" "$CURRENT_CHECKPOINT" "$DETACHED_LAYERS" \
  "$STORE/first" --base-metadata "$BASE_METADATA"
ln -s first "$STORE/current"
```

The foreground app wrapper starts `anton-checkpoint-mount --generation "$STORE/current"` and attaches the corresponding overlays in its private namespace. Its SIGTERM handler stops using those worktrees, closes their descriptors, detaches the overlays with ordinary unmount, then detaches the lower and waits for the FUSE daemon. It writes a fresh invocation-specific quiescent marker only after those steps succeed. `KillMode=mixed` lets the wrapper order teardown before systemd kills remaining processes.

```sh
systemd-run --user --collect --unit "$UNIT" \
  --property Type=exec --property KillMode=mixed --property TimeoutStopSec=20s \
  --setenv "ANTON_BIN=$BIN" --setenv "ANTON_STORE=$STORE" \
  --setenv "ANTON_QUIESCENT=$QUIESCENT" --property "ExecStopPost=$STOP_HOOK" \
  -- "$APP_WRAPPER"
```

The stop hook checks both systemd’s result and the wrapper’s marker. Use the same UID mapping for the hook and app. The smoke uses separate unprivileged namespaces with the same mapping after teardown.

```sh
#!/bin/sh
set -eu
if [ "${SERVICE_RESULT-}" = success ] && [ -f "$ANTON_QUIESCENT" ]; then
  if ! unshare -Urnm --propagation private -- \
    "$ANTON_BIN/anton-checkpoint" advance "$ANTON_STORE"; then
    printf '%s\n' 'Checkpoint advance deferred' >&2
  fi
fi
```

The tested failure was an independently held layer lock. The hook also gates failed app shutdown on `SERVICE_RESULT` and the quiescent marker. System-wide cleanup and abrupt host shutdown are outside this fixture.

## Reproduce

Use a user login session with its systemd bus, Linux FUSE and OverlayFS, unprivileged user namespaces, Python 3.11+, Git and util-linux. Supply the source-built archive, checkpoint and mount binaries with `advance` and generation-aware mount support. Use disposable ext4 scratch.

```sh
python3 -B verify.py --bin-dir "$BIN" --scratch "$SCRATCH" --output "$RESULT"
```

[Raw service results and binary hashes](linux-result.json)
