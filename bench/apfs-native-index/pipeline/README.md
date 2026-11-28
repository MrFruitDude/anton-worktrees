# Stage overlap in T3's APFS cache

Overlapping destination stat collection with the remaining subtree clones shortened the median clone-to-index interval by 4.3 ms. The end-to-end RPC result varied with run order.

| Public 6,001-file source fixture | Warm create median | Warm create p95 | First status median |
|---|---:|---:|---:|
| Original cache path | 191.2 ms | 221.0 ms | 25.9 ms |
| Four concurrent subtree clones | 191.8 ms | 210.6 ms | 26.2 ms |
| Concurrent clones and stats | 188.3 ms | 234.3 ms | 26.7 ms |

The exact-hit experiment allowed each completed subtree's destination stats to be read while the remaining clones finished. Relative to concurrent cloning alone, it was faster in two of four blocks. One block was 22.7 ms slower. The host was busy. These paired data do not establish a latency improvement.

All 84 real worktree RPCs returned the expected branch, clean Git status and content checksum. Each of the 72 hits shared all eight sampled file clone IDs with its cache. Injecting a typed error after one subtree clone produced a clean native Git fallback. The next retry hit the cache. One earlier run left the incumbent cache disabled due to an incorrect harness label. It was excluded and the complete schedule was repeated with settings and clone hits verified in every profile. The changes ran only in private copies of T3's bundled code. [Paired request observations and fault control](trials.json) · [Phase summaries](summary.json)
