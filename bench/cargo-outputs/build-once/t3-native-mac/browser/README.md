# Warm T3 browser navigation during Cargo builds

This holdout used the Apple M1 Mac mini, packaged T3 .5413 and headless Google Chrome via localhost DevTools Protocol. The study used four fresh T3, Chrome and Cargo profiles in mirrored stock/seed and seed/stock pairs. Each profile created four worktrees with T3 native fast checkout enabled. APFS clone IDs proved a cold checkout followed by three hits.

A private SQLite fixture supplied four synthetic threads with 40 messages per thread. The harness paired Chrome with the private server, warmed all four threads, and recorded four idle clicks before and four after the build sequence. Each active click started after a compiler process was observed and ended when the target URL and expected transcript marker were both visible. All 16 active click intervals were fully within a successful compiler process interval. The stock arm clicked during zerocopy compilation and the seeded arm clicked during app compilation with zerocopy reported fresh. The one-time dependency seed preparation was measured separately and took 2.47–2.65 s. Each app ran and printed `11 98`, and Git stayed clean.

| Per-profile median, stock → seed | Pair 1 | Pair 2 |
| --- | ---: | ---: |
| Active warm navigation | 42.8 → 43.4 ms | 44.15 → 42.15 ms |
| Idle warm navigation | 41.05 → 42.15 ms | 41.45 → 41.70 ms |
| Cargo build, excluding seed preparation | 2370 → 179 ms | 2322 → 175 ms |

This small local workload showed no consistent warm navigation improvement. It does not establish behavior for desktop rendering, longer transcripts, multiple users, or a click during the one-time seed preparation. The existing T3 workflow comparison and calibrated APFS image study have separate timing boundaries.

## Reproduction

Use the same archive, offline registry and arguments as the [checkout-to-build run](../README.md). Run `python3 study.py` with those arguments on a Mac with Google Chrome. The script starts a private loopback server and disposable Chrome profile, and makes no model-provider calls. Keep the private server logs local. [Raw clicks and compiler events](trial.json) · [Paired summary](summary.json) · [Runner](study.py)
