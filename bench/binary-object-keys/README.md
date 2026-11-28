# Binary object-key feasibility

## Result

Fresh V5 queues used 1,597,440 bytes versus 2,043,904 bytes for V4 on this sparse 13-root fixture, or **21.8% less database space** (390 versus 499 pages of 4 KiB). Both formats contained 10,413 file rows and produced the same canonical row hash. Each arm examined 9,612 files and accepted the same 105,513,468 bytes.

Across two balanced pairs, median worker CPU was 1.233 s for V4 and 1.412 s for V5. The small sample and variable host load limit timing and I/O conclusions.

## Method

Native Linux Btrfs, x86-64, Linux 7.2.15, `compress=zstd:3`. Two counterbalanced pairs ran the release control and candidate over the same public T3 revision (`c48413adf9ccba9aace252012155bdc8e99b9e5a`), with the `packages/client-runtime,packages/shared` sparse cones, source plus twelve linked worktrees, and the same maintenance budgets. The source fixture was read-only. Each trial created fresh queue state and ran until idle.

The fixture had 855 sparse-index entries and 801 eligible tracked file entries per root. Canonical row comparison decoded packed OIDs back to their hex representation and compared the ordered identity/content records. Both arms matched exactly. The V5 writer stores Git SHA-1 OIDs as 20 bytes and SHA-256 OIDs as 32 bytes. A separate native Btrfs test exercised both object formats, sparse-index handling, and repeated exact rows.

| Pair | Format | Worker wall | Worker CPU | Input blocks | Output blocks | SQLite allocated |
|---|---|---:|---:|---:|---:|---:|
| 1 | V4 | 5.31 s | 1.053 s | 7,776 | 34,656 | 2,043,904 B |
| 1 | V5 | 14.09 s | 1.541 s | 55,488 | 34,040 | 1,597,440 B |
| 2 | V5 | 9.74 s | 1.284 s | 544 | 34,712 | 1,597,440 B |
| 2 | V4 | 29.09 s | 1.413 s | 65,224 | 41,416 | 2,043,904 B |

Host load ranged from 15.6 to 20.3. The table reports process-level block I/O.

## Compatibility and lifecycle

V5 is an opt-in, fresh-queue format. Only `ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS=1` enables it. `=0`, empty, or any other value does not. Existing V2, V3, or V4 databases retain precedence when creating a fresh V5 would otherwise be enabled. Their existing format is preserved. A focused test populated V4 first, scanned with `=0`, then `=1`, and verified the V4 file stayed byte-identical and no V5 file appeared. The same integration test confirmed V5 creation for SHA-1 and SHA-256.

Downgrade costs space and rebuild work. The exact V4 control ignored a V5-only queue and created its own V4 state (413,696 B in the compatibility trial). The V5-capable binary later resumed V5 and reindexed a changed worktree while preserving V4. Both formats remain on disk until separately cleared. Older binaries cannot read V5.

[Experimental Rust source and compatibility tests](https://github.com/MrFruitDude/anton-worktrees/tree/6b71cf219ce4d027846dbca38c985a7301e6b059)

## Verification

- Full `cargo test --locked`: 35 tests passed, including 14 unit, 1 binary-key integration, 5 installer, 5 Linux worker, 6 native CLI, and 4 registry tests.
- `cargo clippy --locked --all-targets -- -D warnings`: passed.
- The partial-maintenance scenario passed with the final release binary and `ANTON_EXPERIMENTAL_BINARY_OBJECT_KEYS=1`; resume, changed revision, clean idle, and unchanged file snapshots were verified.
- Final candidate SHA-256: `321bc4e57de0f7572d36d2383410f5ce9b2ca8d02588df26280fa608631d6287`.
- Final source file SHA-256: `f511d6698e23379a840cdac2f525c39603804c46c4bffec364bf9128d1226364`.
- Final raw run SHA-256: `fd1ce9823901550ca8323d6491ce75f3d5547a5c65c47cb6889a5e7b902b59d2`.

Raw records: [`results-final-btrfs.json`](results-final-btrfs.json). The runner is [`run.py`](run.py). The earlier `results-btrfs.json` covers a preliminary build.

On the initial plain-Btrfs CI run, V4 had already shared the fixture used to assert new V5 sharing. The corrected test writes an independent inode before exercising V5. The six native builds then passed. [Test fix](https://github.com/MrFruitDude/anton-worktrees/commit/0e5832c31641584754492dd3f86f6aa96cf82907) · [CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46193003426)
