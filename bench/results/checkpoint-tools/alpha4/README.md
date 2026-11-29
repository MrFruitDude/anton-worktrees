# Linux checkpoint alpha.4 download verification

The Linux x86-64 and ARM64 CI jobs each unpacked and exercised the shipped binaries on real Git worktrees. Both public archives matched their SHA-256 files. The following results use the downloaded x86-64 package on a separate Linux host. [Release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/checkpoint-v0.1.0-alpha.4) · [Native release jobs](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46317792180)

| Test | Observed result |
|---|---|
| [Idle stop hook](idle.json) | Four matched pairs with the archive evicted. Median close fell from 371.83 ms with alpha.3 to 2.26 ms with alpha.4. Charged disk reads fell from 77,836,288 bytes to zero. With resident pages, medians were 378.60 and 2.50 ms. Changed data and older receipts exercised the full path. |
| [Writable rollbacks](fork.json) | Four ordinary Git worktrees, one actual 15.78 MB Rust library and two edited sessions. Current state and two separately writable rollback views occupied 4,898,816 bytes after the harness retired its verified disposable predecessors. Keeping the native rollback layers used 36,458,496 bytes. Three full native ext4 copies used 189,992,960 bytes. A new rollback write raised Anton to 20,688,896 bytes. All eight Rust builds produced the same executable. |
| [Packaged T3](t3.json) | Four terminal builds across two generations preserved file attributes and produced the same executable and output. |
| [Systemd stop and restart](systemd.json) | A supported edit advanced the pointer. An unsupported edit remained in its native layer. A held lease deferred the close. The expected bytes survived all three restarts. |
| [Bundle smoke](bundle.json) | Cross-namespace lease, stale checkpoint, independent writable rollback, idle generation and private edit checks passed. |

Allocation includes the archive, receipts, Git metadata, private layers and saved page profiles. The ext4 native snapshot arm used full copies. Existing generations remain on disk until their owner retires them. Idle results measure a detached stop hook. Application startup and checkout speed are measured separately. [Capacity chart and scope](../../../cargo-outputs/mixed/chunks/managed-close/compact-history/README.md) · [Direct T3 speed comparison](../../../cargo-outputs/mixed/chunks/managed-close/t3-native/README.md)
