# Four packaged T3 worktrees building a Rust app

The M1 Mac mini created, built and ran four worktrees in **3.65 and 3.80 seconds** with the private dependency seed. Stock Cargo took **11.27 and 9.73 seconds** in the two matched pairs. Each trial started with an empty T3 checkout cache. The timer includes the first native checkout, every subsequent checkout, first Git status, all Cargo work including seed preparation, and launching each executable. Both arms kept T3's built-in fast checkout enabled.

![Measured time for four T3 checkouts, Cargo builds and executable launches in two reversed pairs](checkout-through-build.png)

| End point | Stock Cargo | Private dependency seed |
|---|---:|---:|
| First worktree runnable, pair 1 | 3.42 s | 2.69 s |
| First worktree runnable, pair 2 | 2.50 s | 2.77 s |
| Each of the three repeat worktrees runnable, both pairs | 2.40–2.64 s | 0.31–0.36 s |
| All four runnable, including fixture and T3 startup, pair 1 | 14.10 s | 6.06 s |
| All four runnable, including fixture and T3 startup, pair 2 | 11.91 s | 5.88 s |

Each arm used a fresh private profile, a persistent authenticated connection to T3 v0.1.14-nightly.20261128.5413, and four real `vcs.createWorktree` requests. The fixture was a small application linked to `zerocopy 0.8.66` under Cargo 1.93.0. APFS clone IDs confirmed one cold checkout and three native T3 hits per profile. The seed took 2.33–2.34 seconds to prepare. Each seeded worktree then compiled its own application with an independent, writable clone of the dependency output. Two simultaneous edits produced their own expected executable outputs and left the other worktrees clean. [Raw trials](trial.json)

The checkout RPC alone took 120–235 ms across all arms. Most of the observed gain came after checkout. Two pairs on one host establish a repeat-build benefit for this dependency. This test did not time browser navigation or collect whole-device I/O. A separate Chrome study observed all 16 warm sidebar clicks during real compilation. In paired trials the median moved from 42.8 to 43.4 ms and from 44.15 to 42.15 ms. Native-volume trials measured retained storage, CPU and I/O for the same dependency. [Browser holdout](browser/README.md) Path-sensitive builds still need their own compilation. [Volume results and compatibility controls](../README.md)

## Reproduction

Use a disposable APFS directory, the Apple Silicon package whose SHA-256 is recorded in the raw trials, Node with WebSocket support, and an offline Cargo registry containing the locked dependencies. The runner imports this repository's [T3 connection](../../../results/checkout-macos-rc2/harness/t3/persistent.py), [Mac measurement helpers](../mac/cache_trial_mac.py), and [Cargo fixture](../zerocopy_trial.py). The runner checks both the T3 version and executable digest.

```sh
python3 t3_cargo.py --t3 "$T3" --node "$NODE" --cargo "$CARGO" \
  --registry "$FIXTURE_REGISTRY" --parent "$APFS_SCRATCH" --output trial-new.json
```

The plot reads the four complete trials in execution order. [Runner](t3_cargo.py) · [Chart source](plot.py)
