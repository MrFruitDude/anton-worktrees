# Downloaded Anton releases in packaged T3 on APFS

Downloaded RC7 fixed the standalone warm miss in T3. Across two fresh profiles per route, RC7 and T3’s built-in cache hit all six post-warm checkouts. RC6 reported `warm=true` and missed all six. Each RC6 miss created an adapter request carrying the actual Homebrew Git executable, confirming that T3 used the installed adapter.

| Route | Warm cache hits | Cold create + first status, blocks 1 / 2 | Median warm create + first status, blocks 1 / 2 |
| --- | ---: | ---: | ---: |
| Built-in T3 cache | 6/6 | 178.5 / 197.9 ms | 195.8 / 196.0 ms |
| RC6 standalone warm, installed adapter | 0/6 | 216.6 / 216.7 ms | 244.6 / 239.7 ms |
| RC7 standalone warm, installed adapter | 6/6 | 219.0 / 237.3 ms | 238.6 / 249.3 ms |

The built-in route had the lowest measured warm latency in both blocks. RC6 missed despite publishing a seed, and RC7 did not show a consistent latency reduction against RC6 in this small fixture. Every warm T3 and RC7 hit shared all eight APFS clone stream IDs with its cache. RC7 also recorded exactly one `seed-hit` per request. No cold call hit a cache.

## Scope

- Official T3 Apple Silicon nightly `v0.1.14-nightly.20261129.5452` at `58a4e599629d8cb5eaf8e61145ce8c790e4b1236`. The archive matched its release asset SHA-256 `9fd6e418330d7a351ed1ea8f7401a362e3c751e41e4bced252fdec1832906b5d`. The run also pins the executable and fixture SHA-256 values. [T3 release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261129.5452)
- Mac mini M1, APFS, macOS 27.0.1 build 26A434, Homebrew Git 2.52.0, Node 25.4.0. The fixture was the eight largest regular TypeScript/TSX files by size from the pinned 6,001-file public T3 bundle, re-committed together. The files totaled 7,016,165 bytes.
- Two fresh blocks in reverse order, with one cold and three warm real `vcs.createWorktree` calls per profile. The persistent WebSocket carried the RPCs. The combined timer started before each request and ended after the immediate external `git --no-optional-locks status`. Content verification and warm preparation were outside that timer. RC6 and RC7 registration happened after their cold calls so the initial standalone warm faced no queued request carrying a Git identity.
- T3’s `fastWorktreeCheckout` setting read back enabled only for the built-in arm. Each Anton adapter was installed through the released binary with a private HOME and a launchctl stub, then exposed on PATH to T3. RC6 registration took 41.8–45.6 ms and standalone warm took 77.5–80.7 ms. RC7 registration took 39.7–55.7 ms and standalone warm took 67.4–76.7 ms. The built-in cache was already visible at the readiness check after cold status and fixture verification, so the run does not isolate the built-in cache preparation duration.
- All 24 checkouts matched the expected branch, commit, index, file modes and SHA-256 bytes, with clean first status. A same-size edit after the mtime second rolled over was reported unstaged on each profile’s last tree. Source, three sibling trees and cache bytes stayed unchanged. A separate browser trial on the same Mac checked the destination URL and visible transcript after every click. [72 thread opens](ui/README.md)

## Reproduce

Use the pinned Apple Silicon T3 and Anton executables and the fixture bundle from the earlier public source holdout. Start from a dedicated private APFS scratch directory and remove it after reading the results. [Fixture builder](../../../../results/checkout-macos-rc2/harness/build_t3_fixture.py)

```sh
/opt/homebrew/bin/python3 bench/btrfs-ranges/worker-cost/installed-git/t3-macos/run.py \
  --t3 "$T3_BINARY" --rc6 "$RC6_BINARY" --rc7 "$RC7_BINARY" \
  --fixture "$FIXTURE_BUNDLE" --scratch "$PRIVATE_APFS_SCRATCH" --output "$OUTPUT_JSON"
```

[Runner](run.py), [per-checkout results and checksums](results.json), [Anton release checksums](../macos/released-sha256.txt).
