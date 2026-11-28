# Packaged T3 nightly .5413 with Anton RC4 on Linux

The holdout used downloaded T3 `v0.1.14-nightly.20261128.5413` and Anton RC4 x86-64 musl on one Linux x86-64 host with Btrfs. Four disposable profiles ran in stock, RC4, RC4, stock order. Each made four first visits and 36 repeated opens across four synthetic threads with 12 messages each. The packaged app ran in Chromium through ChromeDriver. An in-page click started each timer, and the expected visible transcript marker stopped it. The harness also checked the route after every click. No provider turns were requested. [Raw observations and host versions](raw.json)

## Native checkout and background sharing

Each profile created three same-revision worktrees on different branches and one divergent worktree. All 16 authenticated RPCs used one native Git worktree add each and passed branch, HEAD, tracked mode and content, and clean-status checks. Neither arm advertised T3's fast-checkout capability. Its toggle defaulted off, saved a true value across restart, and read back false after reset. No checkout cache directory appeared in the sampled profiles.

For the RC4 profiles, the normal registered maintenance command ran to idle before browser measurement. The kernel accepted 8,355,840 logical bytes per profile. FIEMAP confirmed the matching sample extents became shared and the divergent sample stayed distinct. The stock sample stayed independent. Source and worktree manifest checks passed after maintenance. Accepted bytes are logical bytes processed by the kernel. Whole-volume allocation was outside this experiment. [Native and FIEMAP observations](raw.json)

## Browser results

| Profile or route | First visits | Median ms | p95 ms | Repeats | Median ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Block 1 Stock | 4 | 650.9 | 3290.4 | 36 | 99.9 | 208.8 |
| Block 1 RC4 | 4 | 447.2 | 931.4 | 36 | 88.4 | 190.0 |
| Block 2 RC4 | 4 | 257.6 | 790.9 | 36 | 73.4 | 247.5 |
| Block 2 Stock | 4 | 850.8 | 1364.5 | 36 | 176.3 | 585.0 |
| Stock pooled | 8 | 681.0 | 3290.4 | 72 | 119.9 | 395.8 |
| RC4 pooled | 8 | 286.8 | 931.4 | 72 | 82.6 | 200.4 |

p95 uses the nearest-rank method and is the maximum for the first-visit rows. Repeats are nested within two profiles per route. First visits include one initial interface load per profile. The host had 6 logical CPUs and the sampled one-minute load ranged from 10.3 to 17.6. Timing applies to this generated fixture and local browser path. Two profiles per route are insufficient to establish a general thread-latency change.

## Reproduce

The T3 archive and SHA256SUMS matched GitHub's asset digests. The archive also matched its SHA256SUMS entry, and the extracted T3 executable matched the archive member. The downloaded static RC4 binary matched the verified release package. The runner checks both executable hashes and versions. [T3 release asset manifest](t3-assets.json) · [Anton RC4 package verification](../package-rc4/README.md)

Use a matching Chromium and ChromeDriver pair, Git, Node with Fetch and WebSocket, and a private Btrfs scratch directory. The runner imports the earlier qualification harness and selects 36 rather than four repeated browser opens for this run. Historical runs retain their original repeat count. [Runner](run.py) · [Shared qualification harness](../t3-linux-5399/harness/qualify.py)

```sh
python3 -B bench/results/t3-linux-5413/run.py \
  --t3 "$T3_BINARY" --anton "$ANTON_BINARY" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --warm-rounds 36 --output "$OUTPUT"
```
