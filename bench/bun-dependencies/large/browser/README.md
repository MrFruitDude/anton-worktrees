# Packaged T3 warm navigation during large Bun sharing

Chromium opened the expected visible transcript on every measured click while
packaged T3 nightly `.5413` ran on Linux/Btrfs. **12 of 16 active warm clicks**
fully contained at least one successful 4 MiB Bun deduplication syscall.
This verifies actual sharing overlap on the fixture. Two pairs give mixed
latency results.

| Pair and order | Stock median / max | Active median / max | Active clicks with proven overlap | Fully enclosed 4 MiB calls |
| --- | ---: | ---: | ---: | ---: |
| 1 · stock then active | 76.05 / 91.9 ms | 72.50 / 73.3 ms | 7/8 | 25 |
| 2 · active then stock | 72.95 / 78.7 ms | 81.55 / 97.6 ms | 5/8 | 20 |

Each pair used one disposable T3 profile with four local synthetic threads and
80 messages per thread. Four first visits warmed each profile and were excluded.
The stock phase ran without a concurrent worker. The active phase started one
low-priority maintenance process per click. Four active clicks lack conservative
overlap proof and remain in the assigned-arm latency summaries. There was no
idle arm. The independent sample is two profiles and there is no general
performance conclusion.

The separate background fixtures had two initially unshared, independent
120 MiB files at the Bun generated-file path. Each pair accepted 30
4 MiB windows in 8 worker passes. FIEMAP showed shared extents afterward.
The background fixture's two payload checksums, tracked manifests, clean Git
status and distinct inodes were unchanged after the worker. The four T3
worktrees per pair passed HEAD, branch, manifest and clean Git status checks
before the browser phase. No provider turns were requested.

The browser harness clicked the sidebar item and ended its timer on the visible
expected transcript marker. It checked the route separately. Strace timed
successful Bun-path `FIDEDUPERANGE` calls returning 4 MiB. The analysis
converted those times to monotonic time with measured clock bounds and counted
only complete syscall intervals inside a conservative click interval. Accepted
bytes describe logical ranges. Physical storage savings remain unmeasured.

The T3 executable matched the pinned release runner SHA-256. The Anton binary
was from source `43c076f8bf1844b6910ace92d296c232da91c0a3`, with SHA-256
`5a53127c7019104bfce3cce7e717b14314466c9eaf126942d99c6bc2aa2230b2`.
Chromium and ChromeDriver were both `158.0.8127.88`. Each pair generated 240 MiB
of Bun payload and about 40 MiB of tracked checkout fixtures. Pairs ran
sequentially and their temporary directories were removed.

Build the [worker used here](https://github.com/MrFruitDude/anton-worktrees/tree/43c076f8bf1844b6910ace92d296c232da91c0a3) with `cargo build --release --locked`. Run on Linux with Btrfs, Chromium, ChromeDriver, Node and strace. The runner checks the T3 package digest and records the actual worker digest. Add `--strict-binary` to require the measured worker build.

```sh
python3 run.py --t3 "$T3" --rust "$WORKER" --strace "$STRACE" --scratch "$BTRFS_SCRATCH" --output results-new.json
```

[Raw observations](results.json) · [Runner](run.py)
