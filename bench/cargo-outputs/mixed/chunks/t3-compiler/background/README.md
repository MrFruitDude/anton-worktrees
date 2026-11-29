# Optional background priming for private Linux mounts

## Results

The installed checkpoint kit was built offline from an immutable export of commit `f758d7b`. Packaged T3 `0.1.14-nightly.20261127.5345` compiled a real `zerocopy` consumer directly in five disposable PTYs. The training build learned 1,440 pages over 32 spans in its target tree. Each control used a fresh mount and the same learned profile.

| Case | Background FUSE payload | Compiler or concurrent FUSE payload |
| --- | ---: | ---: |
| On-demand training | n/a | 51 reads, 5,895,234 B |
| Prime finished before compilation | 49 reads, 5,895,234 B | 0 reads, 0 B |
| Stale generation bypass | 0 reads, 0 B | 51 reads, 5,895,234 B |
| Priming and compiler overlap, two runs | Shared interval | 79 combined reads, 8,217,666 B each |

Queueing returned in 0.26–0.31 ms. The completed ahead job's helper took 30.24 ms wall time and 2.73 ms CPU. Its direct compiler command returned the terminal result in 95.80 ms. The two controlled races overlapped by 8.42–8.65 ms and used about 39% more FUSE payload than the on-demand build. The shared counters combine both processes and capture the extra traffic without attributing it to either one. These five runs qualify behavior under the measured conditions. They provide no general latency estimate.

Every binary matched by SHA-256 and printed exactly `98\n`. Each trial verified 501 artifact hashes and four clean Git worktrees. The stale and concurrent jobs left the learned profile byte-identical. All four user units, private sockets, mounts and profiles were removed. T3 ran in a loopback-only network namespace with no provider calls. [Raw evidence](result.json)

## Integration

The application remains responsible for its private user and mount namespace, OverlayFS, Git worktree and immutable generation. When a matching learned profile exists, queue one background job after the mount is ready and let ordinary commands proceed. The priming job consumes a prior profile read-only. T3 sends `rustc` directly to the terminal shell.

The user systemd manager runs outside the private mount namespace. Its transient oneshot connects to a one-use Unix socket under the application's private job directory. A short-lived broker in the mount namespace validates the mount identity and runs the installed `anton-working-set-study warm-exact` helper there. Both the service client and the worker use nice 19 and idle I/O scheduling. The worker inherits the broker's mount and network namespaces. The file-reading process is outside the transient unit's cgroup, so this example collects helper CPU time directly. FUSE daemon CPU and backing-device I/O are outside those helper metrics. The daemon continues to use its existing scheduling settings.

## Reproduce the background experiment in an application

Create a new mode-0700 directory on a filesystem visible to both the mount owner and the user manager. Use a short path for the Unix socket and a private, matching immutable profile. The generation should bind the archive, checkpoint, selected tree and workload. Keep the mount and profile alive until the returned process exits. The caller can reap the process during ordinary cleanup or examine `outcome.json` asynchronously. A missing or mismatched profile should leave the ordinary command on demand.

```python
from pathlib import Path
from tempfile import mkdtemp
import json
import prime

# Call from the same namespace as the new FUSE mount.
def schedule(lower_mount, lower_target, profile, generation, installed_helper,
             app_private_dir, user_runtime_dir):
    directory = Path(mkdtemp(prefix="prime-", dir=app_private_dir))
    mount = lower_mount.stat()
    config = directory / "job.json"
    config.write_text(json.dumps({
        "namespace": prime.mount_namespace(),
        "mount": str(lower_mount),
        "mount_dev": mount.st_dev,
        "mount_inode": mount.st_ino,
        "lower": str(lower_target),
        "profile": str(profile),
        "helper": str(installed_helper),
        "generation": generation,
    }))
    return directory, prime.queue(config, user_runtime_dir)

# Treat an OSError while scheduling as a bypass. Launch the terminal as usual.
# Reap any returned job outside the launch path.
```

Only enqueue trusted application-owned paths. A unique job directory keeps concurrent or stale requests independent. The immutable profile is produced by the kit's helper after a qualifying build, or by a matching supervised session. Shell commands, profiles and mounts have their ordinary lifetime. The service is transient, uses `--collect`, and has a startup timeout.

## Reproduce

Use an immutable source export of Linux checkpoint kit commit `f758d7b`, the recorded archive and inventory, packaged T3 and its matching Rust toolchain. Set `TMPDIR` to ample scratch if the default temporary filesystem has a quota.

```sh
cargo install --offline --locked --path "$REPO/crates/anton-checkpoint-tools" --root "$KIT_ROOT"
python3 -B verify.py --kit "$KIT_ROOT/bin" --t3 "$T3" \
  --archive "$ARCHIVE" --inventory "$INVENTORY" --rustc "$(rustup which rustc)" \
  --runtime-dir "$XDG_RUNTIME_DIR" --scratch "$SCRATCH" --output result.json
```
