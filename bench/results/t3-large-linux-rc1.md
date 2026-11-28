# T3 large Linux worktree benchmark (RC1)

## Scope

Packaged T3 `0.1.14-nightly.20261127.5345` on Linux 7.2.15 / Btrfs (`compress=zstd:3`), using Git 2.56.0 and the packaged Strata Worktrees `0.2.0-rc.1` binary (`cafee7ad99bd99389d5a7cd3133009daeed7b4ca7f6c27eed721db33eeb032a1`). Fixture: 32 deterministic incompressible 4 MiB files (128 MiB tracked), packed Git repository. All arms verified identical HEAD, tree and SHA-256 content manifest. RPCs used one authenticated persistent WebSocket per fresh isolated T3 profile. “Cold” means first RPC in a new T3 profile/process; kernel page cache was not flushed. “Warm” means second RPC in the same profile after status/read/content verification.

Arms: stock T3, foreground Strata Git adapter with a prepared private seed, and T3 with `fastWorktreeCheckout=true`. T3 reported no fast-checkout capability on Linux (`null`), so that arm is only a setting control, not a functioning fast-checkout implementation. Seeded trials each proved one seed hit per create (two per profile). No maintenance service ran. The host has six logical CPUs; benchmark processes were `nice +15` and restricted to one CPU.

## Successful pairs

Each cell gives the persistent WebSocket send-to-response time and the enclosing call wall time in ms. Paired order is shown explicitly. These are individual observations, not stable estimates.

### Run 1: original 20-second T3 startup timeout

The runner used a 20-second startup timeout. It completed two pairs, then the third T3 process startup timed out at 20 seconds. The two completed pairs are retained in full in [`t3-large-linux-rc1-partial-2-pairs.json`](t3-large-linux-rc1-partial-2-pairs.json). The timeout is a failed run condition, not a trial measurement.

| Pair | Execution order | Stock cold / warm | Strata cold / warm | Fast-setting cold / warm |
|---|---|---:|---:|---:|
| 1 | Strata → fast-setting → stock | 644/644; 681/682 | 835/838; 1328/1329 | 1130/1130; 649/650 |
| 2 | Fast-setting → stock → Strata | 651/653; 619/620 | 822/822; 1742/1742 | 908/908; 1011/1012 |

The raw file includes each first-status and first-read cost, all seed-hit records, Btrfs usage, settings RPC timings and verification hashes. This run did not capture load averages.

### Run 2: extended startup timeout, four complete pairs

The startup probe was extended to 90 seconds. Run-start load average was 14.53 / 14.29 / 11.45; per-pair samples appear in the raw records. Load remained very high relative to six CPUs, peaking at 27.49. Do not interpret these numbers as a stable no-regression result.

| Pair | Execution order | Stock cold / warm | Strata cold / warm | Fast-setting cold / warm |
|---|---|---:|---:|---:|
| 1 | Strata → fast-setting → stock | 2274/2275; 1296/1296 | 805/807; 1347/1347 | 979/980; 2042/2043 |
| 2 | Fast-setting → stock → Strata | 1115/1117; 1103/1104 | 10272/10275; 6782/6783 | 1553/1555; 1591/1591 |
| 3 | Stock → fast-setting → Strata | 1814/1814; 1719/1719 | 5045/5048; 3599/3599 | 1639/1640; 1664/1665 |
| 4 | Strata → fast-setting → stock | 678/679; 601/601 | 2263/2263; 2519/2519 | 635/635; 611/611 |

Full raw records, including per-create status/read timings and Btrfs usage, are in [`t3-large-linux-rc1.json`](t3-large-linux-rc1.json). Server and outer times nearly coincide, so the WebSocket/client wrapper added little overhead in these observations.

## First-use costs and storage

`git status` timings are end-to-end command wall times, including process startup. In the Strata arm, the twelve cold/warm observations across both runs ranged from 8 to 2,394 ms; in stock they ranged from 6 to 999 ms. The large spread tracks host contention and prevents a clean comparison. First 4 KiB file-read command timings were 0.047–0.087 ms in run 1 and 0.052–0.084 ms in run 2. These are direct filesystem reads in an RPC fixture. Browser thread-open latency was outside this run.

Seed preparation took about 4.08 seconds. Btrfs `du` confirms that each seeded worktree and seed tree shared 128 MiB (zero exclusive bytes in the worktree/seed rows in the first run); stock allocated about 128 MiB exclusive per worktree. Run 2's source sharing varied under unrelated concurrent activity, so use the per-trial raw `du` output rather than infer a uniform source allocation. The selected 128 MiB random fixture is intentionally incompressible; this benchmark measures dedup/shared extent savings, not a 10x compression ratio. Repeated independent worktrees can share the same 128 MiB extents after seed preparation, while stock worktrees each hold their own copy. Seed creation cost is amortized across worktrees and retained seed storage must be included in any workload-level break-even calculation.

## Limits

- T3 thread-open was `NOT_RUN`: this headless RPC harness did not launch the UI or open a thread.
- Kernel page cache was not flushed; “cold” refers only to a fresh T3 profile/process.
- The host was heavily contended. Run 1 hit its original 20-second startup timeout; run 2 completed with a 90-second timeout but showed large timing variation, including multi-second Strata creates.
- The fast-checkout setting was unavailable according to T3's Linux capability report.
- These results confirm functional seed hits, content parity and Btrfs sharing for this fixture. They do not qualify latency non-regression or support the target of 10x storage reduction for arbitrary repositories.
- The runner's `finally` path cleared the temporary seeds and removed its synthetic fixtures after each run; no `t3-large-linux-*` scratch roots remained at handoff.

The public raw records normalize home and fixture paths and omit the device identifier. The capability names and checkout-setting readbacks are retained.
