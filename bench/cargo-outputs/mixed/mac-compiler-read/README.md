# Apple Clang reading a tracked static library on APFS

Anton v0.3.0-alpha.5 took 35.05 ms longer than native Git at the median within-pair checkout. First compile and link took 8.08 ms longer at the paired median. The immediate full rebuild took 4.24 ms less at the paired median. First and warm build differences varied across pairs.

| Phase | Native Git wall | Anton wall | Paired wall difference | Native Git CPU | Anton CPU |
| --- | ---: | ---: | ---: | ---: | ---: |
| Checkout | 29.87 ms | 63.45 ms | +35.05 ms | 23.66 ms | 95.62 ms |
| First compile and link | 214.14 ms | 222.67 ms | +8.08 ms | 242.25 ms | 245.01 ms |
| Immediate full rebuild | 234.07 ms | 233.16 ms | −4.24 ms | 250.47 ms | 257.04 ms |

Each column is a median across six runs per mode. The paired difference is the median of Anton minus native Git within each pair. CPU is child user plus system time and can exceed wall time. Registration took 41.72 ms and seed warming took 74.55 ms, measured once separately. The individual samples and tool versions are in [macos-apfs.json](macos-apfs.json).

## What ran

Apple Clang compiled 24 library objects with deterministic byte payloads. Apple `ar` created a 6,310,152-byte static library, which was committed to the fixture repo along with the 13 consumer translation units. Each build compiled and linked the same sources against the tracked archive. The consumer read every payload byte and its output matched the expected checksum. The timed interval ended before execution and verification. The warm build deleted the previous executable and issued the same complete compiler command immediately after the first execution. Checkout order alternated between pairs and used the same prepared repository. First build means the first build from a fresh worktree, with normal OS caching.

All six Anton dispatches recorded `seed-hit`. In each pair the Anton archive was edited in place, keeping its inode. Git detected the change. Relinking and executing the edited archive changed the checksum from `802130977` to `802131002`. The source and native sibling retained the original archive hash in all six pairs.

The test used one Apple Silicon Mac with APFS and one synthetic C archive workload. It did not flush page caches, instrument per-file I/O, or exercise Cargo and rustc. Timing differences here combine the effects of checkout, compiler processes, and cache state as measured in their respective phases.

## Reproduce

Download the Apple Silicon archive and its checksum from the matching release. The runner verifies the extracted binary hash. It uses a disposable home and Anton state directory and calls `register`, `warm`, and `dispatch` directly. [Anton Worktrees v0.3.0-alpha.5](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5)

```sh
shasum -a 256 -c anton-worktrees-aarch64-apple-darwin.tar.gz.sha256
tar -xzf anton-worktrees-aarch64-apple-darwin.tar.gz
python3 run.py --binary ./strata-worktrees --pairs 6 > macos-apfs.json
```
