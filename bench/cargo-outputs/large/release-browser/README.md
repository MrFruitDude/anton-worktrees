# Released alpha.5 on packaged T3 Linux

All 96 warm clicks opened the expected visible transcript. The alpha.5 worker
process overlapped 22 of its 48 measured clicks. One click fully contained
four complete successful kernel range comparisons. The stock arm ran
without maintenance.

| Pair and order | Stock median / p95 | Alpha.5 median / p95 | Clicks during maintenance | Clicks enclosing a successful call |
| --- | ---: | ---: | ---: | ---: |
| 1 · alpha.5 then stock | 127.75 / 173.2 ms | 107.25 / 175.7 ms | 2/12 | 0 |
| 2 · stock then alpha.5 | 108.35 / 184.8 ms | 143.25 / 212.9 ms | 12/12 | 0 |
| 3 · alpha.5 then stock | 90.55 / 104.4 ms | 95.20 / 178.3 ms | 3/12 | 1 |
| 4 · stock then alpha.5 | 121.45 / 357.7 ms | 92.75 / 233.9 ms | 5/12 | 0 |

The alpha.5 median was lower in two pairs and higher in two. Nearest-rank p95
is the maximum of the 12 clicks per arm. This holdout establishes that
navigation completed during sharing under the tested conditions. The four
paired observations leave the latency impact inconclusive.

## Method

- Each pair used a fresh packaged T3 profile with four synthetic threads and
  80 messages per thread. Four first visits warmed each profile before the
  12 measured clicks per arm. The arm order was randomized from two copies
  of each order with a fixed seed. Every measured click checked the visible
  transcript and route in Chromium. T3 created its four worktrees using
  ordinary Git, and each checkout passed branch, commit, status and tracked
  manifest verification.
- The test ran offline on Btrfs in a private Linux network namespace with
  loopback only. It used the locally installed T3 nightly
  `0.1.14-nightly.20261127.5345` and released Anton Worktrees
  `0.3.0-alpha.5` x86_64 musl. The worker binary matched the payload in the
  checksum-verified release archive.
- The candidate launched one burst at the start of its arm with
  `STRATA_CARGO_OUTPUTS=1`, CPU nice 15 and best-effort I/O priority 7. Clicks
  ran normally while maintenance executed. The harness waited for the
  candidate burst to exit before any following stock arm. Each burst worked
  on two separately written copies of each of two real Zerocopy .rlibs.
- A seccomp/ptrace wrapper records conservative pre-entry and post-exit
  bounds for each Cargo `FIDEDUPERANGE` call on the static release binary.
  Process overlap records whether the maintain interval intersected a
  conservative interval known to be inside the browser timer. Kernel overlap
  requires that this same click interval fully contain the traced call
  bounds.
- Across four pairs, the kernel accepted 122,747,568 logical bytes in 36
  Cargo calls. FIEMAP confirmed sharing at the edited block. Hashes,
  tracked manifests, clean status, distinct inodes and write isolation in
  both directions passed. Each pair used about 132 MB of apparent scratch at
  readback. The disposable profiles were removed.

[Raw observations](results.json) · [Recomputed summary](summary.json) ·
[Verification](verify.py)

## Reproduce

Use a Linux x86-64 Btrfs host, the release's static musl archive and its extracted binary, the packaged T3 executable, and the two verified debug and release libraries from the [fixture](../README.md). Supply their absolute paths through the environment variables below. Keep the runner and its adjacent browser helpers in their repository layout.

```sh
cc -Wall -Wextra -Werror -O2 -o trace trace.c
export T3 ANTON ARCHIVE DEBUG_RLIB RELEASE_RLIB
timeout 12m unshare -Urn sh -c 'ip link set lo up && exec python3 -B run.py --t3 "$T3" --candidate "$ANTON" --archive "$ARCHIVE" --trace ./trace --output results-new.json --artifacts "$DEBUG_RLIB" "$RELEASE_RLIB"'
python3 -B verify.py results-new.json
```
