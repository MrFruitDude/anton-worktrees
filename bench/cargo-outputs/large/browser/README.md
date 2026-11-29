# Packaged T3 navigation during Cargo artifact sharing

All 16 measured warm clicks opened the expected transcript. Seven of eight
candidate clicks intersected a successful Cargo deduplication syscall. The
control submitted zero Cargo ranges.

| Run order | Control median / max | Candidate median / max | Candidate clicks with overlap |
| --- | ---: | ---: | ---: |
| Control then candidate | 635.7 / 731.9 ms | 209.2 / 242.8 ms | 3/4 |
| Candidate then control | 396.5 / 436.2 ms | 257.4 / 597.0 ms | 4/4 |

The candidate accepted 61,373,784 logical bytes across 18 calls in each order.
No complete 4 MiB syscall fit wholly inside a timed click. The test used two
independent profiles under high, changing host load. These timings establish
that navigation completed during sharing in this scenario. Latency impact
remains inconclusive.

The test uses T3 nightly `0.1.14-nightly.20261127.5345` on Linux/Btrfs with Chromium and ChromeDriver 158. The previously pinned .5413 extraction was unavailable. The CLI and the running service each report their version. The runner records artifact and executable hashes.

Each order uses a fresh account-free T3 profile on loopback in a private Linux network namespace. The harness creates four Git worktrees through the packaged service, verifies their branch, head, tracked content and clean status, and inserts four synthetic transcripts. Four first visits warm the profile. Measured clicks open each thread once per arm and wait for the expected visible transcript marker. The final route is also checked. No provider runs are involved.

Both worker binaries run against separate registered worktree pairs with `STRATA_CARGO_OUTPUTS=1`. Each pair holds separately written copies of actual Zerocopy .rlib archives in `target/debug/deps`. The candidate worker waits immediately before its first Cargo ioctl so the time of navigation can coincide with sharing. The control uses the ordinary worker with the same opt-in and fixtures. Both use CPU nice 15 and best-effort I/O priority 7.

The trace library intercepts the worker's libc `ioctl` call and forwards `FIDEDUPERANGE` to the kernel. It records the monotonic time immediately before and after the call, its return code, per-destination status, accepted range and source/destination paths. The raw output keeps Cargo call statuses and intervals and reports overlap only when the kernel interval intersects a conservative interval known to be inside the browser timer. Full enclosure of a 4 MiB call is also counted. The delay and gate create a deliberate overlap condition for qualification. The test does not estimate ordinary overlap frequency.

The harness verifies checksums, distinct inodes, clean Git status and tracked manifests across maintenance. FIEMAP records physical sharing. An in-place edit and restoration on each side verifies that the other side's content remains unaffected. The verifier checks the physical mapping of the edited block. Accepted bytes are logical deduplicated ranges, and the harness does not estimate reclaimed disk space.

Each run used about 321 MB of apparent scratch at readback. Both disposable
profiles were removed. The earlier Chrome socket-length failure, T3 startup
timeout and interrupted attempt are retained here alongside the completed run.

[Raw evidence](results.json) · [Verified summary](summary.json)

The initial attempts hit Chromium's Unix-socket path limit, a service startup timeout and host I/O contention. The completed trials used a short private temporary path and a longer startup timeout. The measured control was the 4 MiB worker; the candidate was the large-file worker before build-unit support. The public runner locates the common benchmark helpers relative to this repository.

Reproduce from this directory with the two binaries, the matching T3 executable and the exported debug and release library from the parent study. Supply absolute paths. [Raw trials](results.json) · [Verified overlap and isolation](summary.json)

```sh
cc -Wall -Wextra -Werror -O2 -shared -fPIC -o trace.so trace.c -ldl
unshare -Urn sh -c 'ip link set lo up && exec python3 run.py --t3 "$1" --candidate "$2" --control "$3" --trace trace.so --scratch "$4" --output results-new.json --artifacts "$5" "$6"' sh "$T3" "$CANDIDATE" "$CONTROL" "$BTRFS_SCRATCH" "$DEBUG_RLIB" "$RELEASE_RLIB"
python3 summarize.py results-new.json
```
