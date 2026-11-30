# Foreground T3 worktree checkout on Btrfs

The official Linux T3 .5452 binary ran with native Git or the installed Git adapter from Anton RC6. T3's fast-checkout setting stayed off. Each corpus ran two fresh profile pairs with reversed order. Each profile ran one cold create and three repeat creates at the same commit on new branches, using a persistent authenticated WebSocket. The first native `git status` started immediately after each RPC. [Raw observations](results.json) · [Anton RC6 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.6) · [T3 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452)

The installer wrote the adapter and unit files into a private HOME and state directory. A trial-local `systemctl` stub consumed installer calls, so no maintenance service ran. The adapter was the first Git on PATH only inside the benchmark server. After the first create, the adapter profile synchronously ran `anton-worktrees warm`. Installation, registration and seed preparation are measured separately. Warm cache hits required both a native seed-hit trace and a matching FIEMAP sample from the seed and new worktree.

The public T3 fixture contains 6,001 tracked regular files and 114,354,961 bytes. The asset fixture contains four deterministic, incompressible 32 MiB files, stored in a 134,259,049-byte Git pack. The first create uses a fresh T3 profile and seed state. The kernel page cache stays in its natural state. All checkouts verify the requested branch, expected commit, clean status and exact mode and content manifest. Each profile also checks that default Git detects a same-size edit with its original mtime restored, peers retain their contents and status, and Git restore recovers the original manifest.

## Results

Each block median covers three repeat creates. Combined times sum the WebSocket round trip and the first external Git status from each request.

| Fixture | Block | Stock create + status | RC6 create + status |
| --- | ---: | ---: | ---: |
| Public source | 1 | 1,546 ms | 4,184 ms |
| Public source | 2 | 1,509 ms | 2,466 ms |
| Four 32 MiB assets | 1 | 1,257 ms | 1,147 ms |
| Four 32 MiB assets | 2 | 1,180 ms | 668 ms |

Across six repeats per arm, the combined median was 1,527 ms stock versus 3,031 ms RC6 for source, and 1,219 ms stock versus 973 ms RC6 for assets. On assets, create-only medians went from 945 to 1,141 ms in block 1 and from 1,107 to 660 ms in block 2. RC6 consistently shortened first status. In block 1 that saving offset a slower create.

| Fixture | Stock cold create + status | RC6 cold create + status | RC6 synchronous seed preparation |
| --- | ---: | ---: | ---: |
| Public source | 2,216 / 1,505 ms | 1,370 / 1,606 ms | 4,176 / 940 ms |
| Four 32 MiB assets | 1,880 / 1,113 ms | 731 / 1,598 ms | 4,635 / 911 ms |

All 12 warm RC6 requests recorded a seed hit and a matching sampled physical extent. All 32 checkouts passed branch, content and clean-status checks. All eight profiles passed the edit and restore control. The first source pair completed before scratch teardown hit a read-only Btrfs seed subvolume. The runner preserved its checkpoint, resumed the remaining profiles and uses explicit seed cleanup before teardown. All scratch directories were removed. Two pairs per fixture on one busy host support a workload-specific observation. The setup cost and variable create-only result limit the asset claim to already-warm create plus first status.

## Reproduce

```sh
python3 -B bench/btrfs-ranges/worker-cost/checkout/run.py \
  --t3 "$T3_BINARY" --anton "$RC6_BINARY" --bundle "$FIXTURE_BUNDLE" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```

[Runner](run.py)
