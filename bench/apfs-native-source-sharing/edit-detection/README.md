# Edit detection on APFS worktrees in packaged T3

T3’s built-in checkout cache missed 9 of 24 same-size edits across five of its twelve measured worktrees. These misses occurred with the unmodified T3 executable, Homebrew Git and no Anton binary on the app’s Git path. Both ordinary Git worktrees and worktrees created by the released Anton alpha.3 adapter reported all 24 edits in their respective trials.

| T3 checkout route | Worktrees tested | Edits detected by default Git status | Same edits detected with alternate index |
| --- | ---: | ---: | ---: |
| T3 with ordinary Git | 12 | 24/24 | 24/24 |
| T3 built-in cache | 12 | 15/24 | 24/24 |
| T3 with released Anton alpha.3, built-in cache disabled | 12 | 24/24 | 24/24 |

Each edit changed a file in place, kept its byte length and restored its exact original modification time. The changed bytes remained readable, peers retained their original bytes, and all 36 checkouts restored cleanly. The outcome concerns Git’s reporting of a changed file. The trial does not estimate how often developers encounter this sequence. [Stock and T3 records](stock-and-t3.json) · [Released Anton records](alpha3.json)

## What distinguished the misses

For every missed edit, the working file’s change time moved within the same whole second as its cached change time. Its cached modification time was older than the index timestamp second. For the other 15 edits in the T3 cache arm, the change-time second differed and Git detected the edit. The raw records include the before and after nanoseconds and the cached fields. T3’s cache writes the final files’ stat values into the new index. [T3 cache checkout](https://github.com/pingdotgg/t3code/blob/e5e6ac0e2c6d464db7280af67f343e10c6b621d7/apps/server/src/vcs/worktreeCheckoutCache.ts#L571) · [Stat encoding](https://github.com/pingdotgg/t3code/blob/e5e6ac0e2c6d464db7280af67f343e10c6b621d7/apps/server/src/vcs/gitIndexStat.ts#L135)

A separate index built by native Git from the same HEAD detected all 72 edits on the same working files. Each comparison used a new index file outside the worktree with optional locks disabled. The application’s index stayed in place. This isolates an index-dependent difference in the first status read. Subsequent index updates and the latency of a production fix require separate qualification. The result explains how the earlier staging prototype could miss an edit on a file below its sharing threshold. [Earlier prototype](../large-files/README.md)

## Method

One Apple Silicon MacBook, ownership-enabled APFS images, T3 nightly `.5413`, Homebrew Git 2.55.0, 6,001-file public fixture. Each of six fresh profiles created one initial worktree and six measured repeats. The stock and built-in routes ran in stock/cache/cache/stock profile order. The released Anton arm ran separately in two further profiles. Checkout start times varied across the second. The two probes targeted a 6,018-byte and a 71,209-byte tracked TypeScript file after the create RPC returned. Git’s normal stat configuration applied throughout. The harness checked the route using APFS clone identities on an untouched file and verified the Anton package digest and every seed hit.

Use the [fixture instructions](../README.md), the .5413 Apple Silicon T3 binary and an empty private scratch directory. Set all path variables below to absolute paths. The runner creates and ejects disposable volumes. Its options change only disposable app profiles.

```sh
runner=bench/apfs-native-source-sharing/edit-detection/probe.py
PYTHONPATH=bench python3 "$runner" --node /opt/homebrew/bin/node \
  --t3 "$T3" --fixture "$FIXTURE" --scratch "$SCRATCH" --output "$SCRATCH/controls.json"
PYTHONPATH=bench python3 "$runner" --node /opt/homebrew/bin/node \
  --t3 "$T3" --fixture "$FIXTURE" --scratch "$SCRATCH" --output "$SCRATCH/anton.json" \
  --anton "$ANTON_ALPHA3"
```

[Probe](probe.py) · [T3 digest](../../results/checkout-macos-rc4-5413/t3-assets.json) · [Anton package digests](../../results/package-alpha3/assets.json)
