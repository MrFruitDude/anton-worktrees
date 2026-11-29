# Anton Worktrees alpha.5

The storage preview adds opt-in sharing for large compiled Rust libraries on Linux Btrfs. It recognizes both Cargo layouts tested, keeps the previous Bun output option, and includes the Git executable lookup and lock-release fixes from main. The default install leaves both generated-file scans off. [Download and verify your package](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.5) · [Enable the Cargo worker](https://github.com/MrFruitDude/anton-worktrees/blob/v0.3.0-alpha.5/docs/experimental-cargo.md)

Twelve ordinary worktrees dominated by the same four Cargo 1.100.1 outputs retained **246.1 MB with stock Git and 22.3 MB with the worker** across two reversed pairs. Writes through remount rose about 8%. The separate resident-only option defers cold files. On four warm worktrees it shared 184.8 MB of duplicate ranges with zero maintenance device reads. These volume measurements used the worker commits identified in each study. [Storage chart and device counters](../../cargo-outputs/large/README.md) · [Resident-only measurements](../../cargo-outputs/large/residency/README.md)

## Checkout on Linux Btrfs

On 128 MiB of packed binary data, a prepared checkout took **42 ms versus 277 ms** with Git. Git finished sooner on all four workloads when the request included the first clean status. Git verifies file contents on first status when Anton supplies an index with blank stat fields. [Git compatibility tests](../index-compatibility.md)

| Packed workload | Git create | Anton create | Git create + status | Anton create + status |
|---|---:|---:|---:|---:|
| 16 binary files, 64 KiB | 8.8 ms | 17.7 ms | 11.4 ms | 22.2 ms |
| 256 text files, 4 MiB | 19.1 ms | 26.5 ms | 37.5 ms | 77.4 ms |
| 128 binary files, 16 MiB | 20.4 ms | 21.1 ms | 79.4 ms | 132.3 ms |
| 32 binary files, 128 MiB | 276.7 ms | 42.2 ms | 982.4 ms | 1,425.8 ms |

Medians use four balanced pairs per workload on one x86-64 host with Git 2.56.0. Each combined observation sums both phases of the same checkout. Preparation is separate and took 1.09 s once for the 128 MiB seed. All 32 worktrees passed content, executable bit, symlink and clean-status checks. The benchmark used the same executable SHA-256 as the published static package. It exercised the Git CLI. [Raw timings and CPU](checkout.json) · [Runner](../../checkout_crossover.py)

## Packaged T3 on Linux

All 96 measured thread opens showed the expected transcript. The released background worker overlapped 22 of its 48 clicks. One click enclosed four complete, successful kernel range comparisons. Median thread-open latency favored stock in two pairs and Anton in two. Four pairs on a shared host leave the effect on latency unresolved. [Observed clicks and per-pair timings](../../cargo-outputs/large/release-browser/README.md)

## Released packages

All six tagged CI targets passed at `da077dbaf50436a6b85589475410dbfff61eb455`. We downloaded all six archives and checked the archive hashes, matching checksum files, GitHub asset digests, CPU architectures and tag. [Tagged CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46293453703) · [Archive and executable hashes](assets.json)

* **Linux x86-64, static musl.** The downloaded package installed on Btrfs and ran a transient systemd user service. It shared a 15,046,506-byte Cargo library, preserved independent edits, and passed native Git edit, move, removal and uninstall checks. Nine additional cases exercised warm, cold, partially cached and differing files, plus unavailable cache queries. [Install](installed-linux.json) · [Cargo service](cargo-service.json) · [Cache controls](cargo-resident.json)
* **Apple Silicon.** The downloaded package installed on APFS. A launchd job warmed a seed and the installed Git shim served it. An edit left the source intact. Native Git status, index and diff matched the ordinary checkout. Move, removal and uninstall passed. [Installed package](installed-mac.json)

Both service tests used disposable homes and real jobs with unique names. Fixture wrappers handled the installer's fixed service labels. The remaining four targets have CI and archive checks. The packaged Mac T3 trials still favor its built-in cache. [T3 comparison and timestamp evidence](../../t3-cache-metadata/clone-proof/anton-seed/direct/relative/README.md)
