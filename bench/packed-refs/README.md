# Faster checkouts in repositories with many packed tags

On a repository with 100,000 packed tags, a warm checkout took **36.8 → 20.4 ms on Btrfs** and **49.0 → 42.8 ms on APFS**. The bounded scan won all 12 pairs on each platform. With zero packed tags, both Anton builds used the same absent-file path. The median difference there was under 0.4 ms.

![Median creation time for stock Git, Anton alpha.3 and the bounded scan on Btrfs and APFS at three tag counts](checkout.png)

Git replacement refs can change which bytes belong in a checkout. Anton checks for them before preparing a seed hit and checks again before publishing it. The previous implementation read the whole packed-refs file into memory and tested every position for the ref prefix. The new implementation searches a 64 KiB buffer, carrying the final 13 bytes into the next read. It preserves the existing loose-ref check and the conservative fallback on a read error. Memory for the scan stays bounded as the file grows.

| Filesystem | Packed tags | Create, Git / alpha.3 / bounded (ms) | Create + first status, same order (ms) | Creation CPU, same order (ms) |
| --- | ---: | ---: | ---: | ---: |
| Btrfs | 0 | 25.5 / 18.2 / 18.3 | 41.3 / 63.5 / 63.6 | 24.6 / 22.1 / 22.2 |
| Btrfs | 20,000 | 25.7 / 22.4 / 19.1 | 41.9 / 67.1 / 64.0 | 24.8 / 26.2 / 23.0 |
| Btrfs | 100,000 | 25.6 / 36.8 / 20.4 | 41.5 / 83.9 / 66.5 | 24.7 / 40.8 / 24.4 |
| APFS | 0 | 26.4 / 40.9 / 41.2 | 40.4 / 70.9 / 71.9 | 22.6 / 52.2 / 52.8 |
| APFS | 20,000 | 28.3 / 44.7 / 44.0 | 42.9 / 75.4 / 74.1 | 24.5 / 56.2 / 55.7 |
| APFS | 100,000 | 27.1 / 49.0 / 42.8 | 41.3 / 82.0 / 71.9 | 23.5 / 60.7 / 54.2 |

Each host ran 108 worktree creations. At each tag count all six orders of stock, baseline and candidate ran twice. The tree contained 128 deterministic files totaling 4 MiB. The two Anton arms were prewarmed. Every creation was followed by ordinary Git status, a byte check for every file, a branch check and an isolated edit. The totals are medians of per-checkout sums. CPU covers child user and system time. These are warm local filesystem measurements. A separate 18-image APFS trial measured the downloaded packages, device traffic, cold-mount behavior and seed preparation. Alpha.4 used 7.6% less CPU than alpha.3 across two creates and statuses, with similar device reads and writes. [Remount and device results](device.md) [Btrfs trials](stream.json) · [APFS trials](apfs.json)

The public Linux x86-64 glibc packages repeated all 108 creates and edits under a different host load. With 100,000 tags, median creation took 37.3 ms in Git, 60.3 ms in packaged alpha.3 and 36.2 ms in packaged alpha.4. Including first status, the medians were 59.9, 110.8 and 89.1 ms. Binary digests match the public releases. [Package holdout](package-linux.json) · [Packaged fallback checks](package-linux-fallback.json)

In separate end-to-end checks a replacement installed after warming changed the requested commit's contents. Each binary handed off to native Git in all four combinations of loose or packed refs and visible or hidden refs. Tests cover every offset across the read boundary, partial prefixes, missing files, a dangling link and an unreadable directory entry. Another candidate asked Git to enumerate the replacement namespace. It took 40.9 ms at 100,000 tags on Btrfs versus 38.0 ms for its paired baseline. [Linux fallback](stream-fallback.json) · [Mac fallback](apfs-fallback.json) · [Enumeration trials](glob.json) · [Reference cases](refs.json) · [Enumeration patch](glob.patch)

## Reproduce

Build the baseline from `v0.3.0-alpha.3` and the bounded scan from `v0.3.0-alpha.4` with `cargo build --release --locked` in separate checkouts. The timed binaries used alpha.3 plus just the scanner change. The release advances the package version. Supply absolute binary paths and a private directory on Btrfs or APFS. Git must be on PATH. Run the Mac test with Homebrew Git first on PATH. The enumeration patch applies to alpha.3.

```sh
python3 bench/packed-refs/bench.py --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --scratch "$SCRATCH" --output "$SCRATCH/results.json"
python3 bench/packed-refs/fallback.py --candidate "$CANDIDATE" --scratch "$SCRATCH"
```

[Timing harness](bench.py) · [Fallback harness](fallback.py) · [Chart source](chart.py)
