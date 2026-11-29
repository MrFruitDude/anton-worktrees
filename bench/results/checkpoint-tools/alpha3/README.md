# Linux checkpoint alpha.3 download verification

The native x86-64 and ARM64 CI jobs each extracted their release package and reopened real Git worktrees. Both downloads matched their SHA-256 files. A separate x86-64 host exercised the published archive writer, checkpoint tools and mount. [Release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.3) · [Tagged CI run](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46315934449)

| Downloaded x86-64 test | Observed result |
|---|---|
| [Lifecycle](bundle.json) | Three compacted closes, an empty session and a retained native session reopened. A cross-namespace close, a second layer owner and a substituted checkpoint were rejected. |
| [Four paired captures](pack.json) | Fourteen edited Cargo files produced the same 217,596-byte checkpoint in both modes. Median automatic packing took 338.75 ms. Explicit packing took 309.19 ms, or 355.28 ms including preparation of the change list. |
| [Packaged T3](t3.json) | Four terminal builds across two generations produced the same executable and output. Supported edits preserved exact file modes and nanosecond mtimes. Closing took 278 and 350 ms. Starting the new FUSE lowers took 21 and 35 ms, before writable overlay attachment. |
| [Systemd user services](systemd.json) | A supported edit advanced the generation. Native changes survived in the retained layers. A held lock deferred the close. All three restarts read the expected contents. |

Tests used private Git worktrees and ext4 scratch. The T3 trial used nightly `0.1.14-nightly.20261127.5345`. Timings are host measurements. The stop-hook work ran after the application detached its mounts. The T3 trial verifies application compatibility across closes and has no stock-Git timing baseline. [Capture method](../../../cargo-outputs/mixed/chunks/managed-close/qualification/README.md) · [T3 runner](../../../cargo-outputs/mixed/chunks/managed-close/t3-terminal/README.md) · [Systemd runner](../../../cargo-outputs/mixed/chunks/managed-close/systemd/README.md)
