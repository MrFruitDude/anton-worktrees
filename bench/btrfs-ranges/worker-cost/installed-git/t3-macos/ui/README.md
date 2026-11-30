# Warm T3 thread navigation on macOS

All 72 measured thread opens reached the correct URL and visible final transcript message. RC7 showed no navigation speedup on this fixture. [Per-click measurements](results.json)

| Checkout route | Median warm open, block 1 | Median warm open, block 2 |
| --- | ---: | ---: |
| Built-in T3 cache | 43.45 ms | 41.40 ms |
| RC6 standalone warm, installed adapter | 42.50 ms | 43.60 ms |
| RC7 standalone warm, installed adapter | 43.30 ms | 46.75 ms |

The T3 server and installed headless Chrome 158.0.8127.37 ran on the same M1 Mac mini, with T3 and Chrome’s DevTools endpoint bound to loopback. The run used packaged nightly `.5452` and the same eight-file public TypeScript fixture as the checkout comparison. The six profiles independently reproduced cache preparation and verified their checkout routes. Built-in and RC7 each hit all six warm creates. RC6 missed all six and queued adapter requests. During browser navigation RC7’s seed-hit count stayed unchanged. [Checkout comparison](../README.md)

Each profile used four synthetic threads, 80 messages per thread, a fresh private T3 and Chrome profile, and a persistent DevTools connection. The timer started at the sidebar click and stopped at the first animation-frame check with both the destination URL and exact visible message 0079. Each profile discarded one four-thread warm-up and measured three four-thread cycles. Both arm order and destination order reversed in block 2. The measurement covers warmed navigation on existing worktrees. It excludes checkout, browser launch, pairing, and provider turns. With two profiles per route and animation-frame sampling, the few milliseconds of spread do not establish a performance difference.

## Reproduce

Use the same binaries and public bundle as the checkout comparison on a Mac with installed Google Chrome and Homebrew Node. Use a dedicated private APFS scratch directory. After reading the results, clear the Anton seed immutable flag with `/usr/bin/chflags -RP nouchg` on that scratch directory before removing it. [Existing CDP destination-marker client](../../../../../cargo-outputs/build-once/t3-native-mac/browser/browser.mjs)

```sh
/opt/homebrew/bin/python3 bench/btrfs-ranges/worker-cost/installed-git/t3-macos/ui/run.py \
  --t3 "$T3_BINARY" --rc6 "$RC6_BINARY" --rc7 "$RC7_BINARY" \
  --fixture "$FIXTURE_BUNDLE" --scratch "$PRIVATE_APFS_SCRATCH" --output "$OUTPUT_JSON"
```

[Runner](run.py)
