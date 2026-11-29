# Faster first Git status on APFS

On 6,001 public T3 source files, a Rust verifier cut checkout plus first status to **499 ms**, against **942 ms with stock Git** and **1,367 ms with Anton alpha.4**. It won all eight paired comparisons with each baseline. In packaged T3 it beat the stock Git route on repeated creates. T3’s built-in cache remained faster.

![Median time for checkout and first status on the command line and for a repeat checkout in packaged T3](checkout.png)

## Checkout and thread navigation

| Route | 128-file CLI create + status | 6,001-file CLI create + status | 6,001-file CLI CPU, both commands | T3 repeat create | Warm browser open, median / p95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stock Git | 65 ms | 942 ms | 975 ms | 1,044 ms | 30.4 / 36.8 ms |
| Anton alpha.4 | 100 ms | 1,367 ms | 941 ms | 1,583 ms | 30.7 / 40.0 ms |
| Same research Git, verifier off | 103 ms | 1,326 ms | 893 ms | 1,566 ms | 31.1 / 38.2 ms |
| Volume-bound verifier | 50 ms | 499 ms | 527 ms | 719 ms | 30.8 / 39.4 ms |
| T3 built-in cache | | | | 261 ms | 29.8 / 38.8 ms |

Each CLI cell is the median of eight paired trials on a MacBook Pro M4 Max. The 16 MiB fixture had 128 files. The public source tree contained 114,354,961 bytes. Git performed 5,981 of 6,001 source content comparisons using the verifier. The other 20 went through native Git. For the source tree, a prepared checkout took 296 ms and the first status took 202 ms. The seed took 906 ms to build once and its certificate added 251 ms and 561,913 bytes. The small fixture used slightly more CPU with the verifier than stock Git, 62 vs. 61 ms. [CLI trials and controls](volume-bound/results.json)

The packaged T3 nightly was `.5413`. Ten fresh profiles ran in forward and reverse order across five routes. Each issued four authenticated create requests. Each profile started cold and every expected repeat hit shared all 6,001 files with the cache. Median cold creates were 1,099 ms stock, 1,186 ms built-in and 1,120 ms with the verifier. The 719 ms repeat result pools six requests across two profiles. Their medians were 696 and 739 ms. Every worktree passed branch, clean status and file checks, followed by one independent edit and restore per profile. The browser reopened four existing synthetic threads with 80 messages each. The 160 warm clicks showed similar navigation times, with 32 observations per route. They do not establish a thread-open speedup. [Packaged RPCs, browser samples and edit checks](volume-bound/rpc.json)

After four checkouts, the source, tracked working files and cache occupied 609 MiB of distinct regular-file data with stock Git, 366 MiB with T3’s cache and 367 MiB with the verifier. This experiment targets refresh latency. It adds a certificate to the existing storage scheme. These file-data counts exclude other volume metadata. [Allocation scope and per-checkout samples](volume-bound/rpc.json)

## Where the reads went

Four counterbalanced trials per route used a freshly mounted private APFS image and four 16 MiB worktrees. After each first status the harness opened one file in the first checkout, read every file in the second and left the last two untouched until verification.

| Median per four-checkout trial | Stock Git | Anton alpha.4 | Volume-bound verifier |
| --- | ---: | ---: | ---: |
| Device reads in four first statuses | 0 MiB | 64 MiB | 0.01 MiB |
| Device reads in setup and measured operations combined | 16.66 MiB | 96.19 MiB | 48.32 MiB |
| Device writes in the same phases | 66.82 MiB | 33.81 MiB | 33.79 MiB |
| First ordinary open and read of 128 KiB | 0.10 ms | 0.10 ms | 0.47 ms |
| First ordinary read of a full 16 MiB checkout | 2.96 ms | 2.99 ms | 32.12 ms |

The verifier avoided reading the two unopened worktrees to determine their status. The checkout read in full still needed 16 MiB when the application opened it. The normal reads ran directly against ordinary APFS files. Earlier hashing by alpha.4 had already put these files in the page cache. The volume driver counted virtual disk operations, including filesystem metadata. Setup includes registration, seed warming and certification. Image attachment, later checksum verification and cleanup fall outside these totals. APFS reported inconsistent free-space deltas across remounts, so this trial supports I/O measurements only. [Per-phase device counters, operation counts and timings](volume-bound/device.json)

## Correctness and scope

The verifier certifies the raw Git blob of each eligible file in the private, immutable checkout seed. It records the Git object ID, path, file length, APFS clone ID and whether the file contains a carriage return. Inside Git’s normal content comparison, it checks the current index object ID and conversions, then queries the working file through the descriptor Git already opened. A single attribute query returns the active device, data length, generation and clone ID. The qualified implementation accepts the generation observed for fresh clones on these hosts. An unavailable or different generation falls through to Git. A shared cache lock keeps a cooperative clear or prune from invalidating the source during comparison. [Rust verifier](volume-bound/proof.rs) · [Certificate writer](volume-bound/certify.py) · [Apple filesystem attributes](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/getattrlist.2)

Two controls changed the design.

- With a writable memory map, a changed file briefly shared its donor’s clone ID while reporting generation zero. Checking only the clone ID would have missed the edit. [Mapped-write and file-replacement observations](original-stream/stream-control.json)
- Two independently formatted volumes assigned the same stream ID to different bytes. After reattachment they also reused the same device number. The first stream prototype incorrectly accepted the other file. The revised verifier checks the persistent volume UUID, takes the active device number from the certificate file and verifies the certificate checksum. On a second Mac it accepted the original after remount and rejected the unrelated file, the receipt copied onto the other volume, and a damaged receipt. [Two-volume control](volume-bound/media.json)

The volume-bound CLI run matched ordinary Git on eight edit controls, including an open writer, a writable mapping, an atomic replacement, staged changes, EOL attributes and a same-size edit with its timestamp restored. All 128 files fell back to normal comparisons when the cache was write-locked or cleared. This prototype supports regular files in SHA-1 repositories and ignores paths with unsupported conversions. It assumes Anton controls the sealed seed and trusts its per-user cache. Restores that deliberately mix cache files from separate histories, other APFS versions, and extended concurrent edit patterns need further qualification. [Native differential controls](volume-bound/results.json)

The released package still works with the user's system Git. This experiment needs a modified Git to call the Rust verifier. It has no production deployment or upstream integration. The raw results include command-level CPU and timing; they do not establish a universal speed or compression ratio.

## Earlier designs and Linux control

The pinned-inode prototype kept up to 230 destination file descriptors per checkout and verified their data generations. Its public-source CLI total was 1,069 ms versus 1,073 ms stock. The following stream prototype dropped the descriptor broker and reached 512 ms versus 1,090 ms stock. Its device-number reuse failure disqualifies it from use. Each prototype had its own control runs. [Pinned CLI](pinned/results.json) · [Pinned T3](pinned/rpc.json) · [Pinned device I/O](pinned/device.json) · [Original stream CLI](original-stream/results.json) · [Original stream T3](original-stream/rpc.json) · [Original stream device I/O](original-stream/device.json)

On Linux Btrfs, Git trace events showed a first content scan for every Anton file in both 16 MiB layouts, 128 and 2,048 files. Stock Git scanned zero in those first statuses. After Git updated its index, the second status scanned zero in both arms. Disabling index preloading did not remove the first scans. The APFS proof has no Linux implementation. [32 Linux checkouts](linux/result.json) · [Trace harness](linux/trace.py)

## Reproduce

Use [the public fixture builder](../results/checkout-macos-rc2/harness/build_t3_fixture.py), [the alpha.4 archive and digest](../results/package-alpha4/README.md), and the [pinned T3 executable](../results/checkout-macos-rc4-5413/README.md). On the test Mac, Homebrew Git was 2.55.0 and rustc was 1.99.0. The Git source archive SHA-256 was `72923418db7b26dfddc21e2268660c5118e560bdfaa09b4489b67b38e9b69c49`. Apply the probe only to a disposable Git 2.55.0 source directory. CLI and T3 JSON record the executable digests.

```sh
study="$PWD/bench/apfs-generation-refresh"
export SCRATCH="$(mktemp -d)"
python3 "$study/patch_git.py" "$GIT_SOURCE"
make -C "$GIT_SOURCE" -j6 git NO_GETTEXT=YesPlease NO_TCLTK=YesPlease NO_PERL=YesPlease NO_PYTHON=YesPlease
export PROBE_GIT="$GIT_SOURCE/git"
export PROBE_LIBRARY="$SCRATCH/volume-proof.dylib"
rustc --edition 2021 -O --crate-type cdylib "$study/volume-bound/proof.rs" -o "$PROBE_LIBRARY"
sh "$study/reproduce.sh" volume-bound cli "$SCRATCH/cli.json"
sh "$study/reproduce.sh" volume-bound rpc "$SCRATCH/rpc.json"
sh "$study/reproduce.sh" volume-bound device "$SCRATCH/device.json"
```

Set `FIXTURE` to the fixture repository, `ANTON` to the release executable and `T3` to the packaged app executable. For browser samples set `CHROMIUM` and `CHROMEDRIVER` to a matched Chrome for Testing pair. The original pinned arm also requires an alpha.4 source copy built with [the capture callback](patch_anton.py) and supplied as `CAPTURE_BIN`. The older stream implementation exists only to reproduce its negative controls. Use the [covered measurements](summary.py) and [figure script](chart.py) to regenerate the tables and figure.
