# APFS source sharing on the 6,001-file T3 fixture

The existing plain-file safety checks exclude every source file in the regular Homebrew setup tested here. A second setup using Apple launch tools and a private executable copy without provenance attributes demonstrated source sharing for all 3,343 eligible files, covering 109,452,495 logical and 116,781,056 allocated bytes. The setup did not strip attributes from the fixture or its disposable worktrees. The prototype remains an experiment on top of Anton RC4.

| Setup | Donor outcome |
| --- | --- |
| Homebrew Python 3.14.8 and Git 2.55.0 | Zero shared files. The 3,343 size-qualified files carry `com.apple.provenance`. The other 2,658 are below 4 KiB. |
| Homebrew Python and Apple Git 2.54.0 | Same provenance and zero shared files. |
| Apple Python 3.9.6, Apple Git and byte-identical private Anton executable copied with `/bin/cp -X` | 3,343 shared files. All other files are below 4 KiB. |

Each row used a fresh APFS image with ownership enabled, effective uid 501 and group 20, isolated HOME and XDG paths outside the measured image, and the same packaged T3 .5399. The first default-group image inherited group 0, which is outside the donor policy for this effective group. That attempt also missed its first warm create and was excluded from capacity comparison. The Homebrew arm with group 20 had two confirmed warm hits and preserved the native oracle. The Apple positive smoke arm had two confirmed warm hits, each with all 6,001 seed clone IDs and the expected 3,343 source clone IDs. It edited a source-shared path, checked isolation from source, seed and sibling, and restored clean Git status. [Homebrew raw](homebrew.json) · [Apple Git with Homebrew Python raw](apple-git-homebrew-python.json) · [Positive smoke raw](apple-positive-smoke.json)

## Forty checkouts with Apple’s launcher and Git

![Matched cold-start and prepared APFS volume sizes for 40 worktrees](forty-comparison.png)

| Route | Whole volume above empty | Stock ÷ route | Verified cache hits |
| --- | ---: | ---: | ---: |
| T3 stock | 5,412,941,824 B | 1.00× | 0 |
| T3 built-in | 404,910,080 B | 13.37× | 40 |
| Anton RC4 exact-only | 405,028,864 B | 13.36× | 40 |
| Anton donor candidate | 288,821,248 B | 18.74× | 40 |

The candidate saved 116,207,616 B against exact RC4 and 116,088,832 B against the built-in cache. Each cache arm had 240,040 verified seed-to-worktree clone ID matches. The candidate also had 133,720 source-to-worktree matches. All 160 worktrees passed content, file-mode, HEAD, registration and Git index checks. Every arm detected and restored an in-place edit. All four had one native priming checkout removed before the 40 measured requests. [Validated summary](summary.json) · [Stock](apple-stock-forty.json) · [Built-in](apple-builtin-forty.json) · [Exact](apple-exact-forty.json) · [Candidate](apple-candidate-forty.json)

Capacity counts the source working tree, Git objects, T3 profile database, cache payload and index, and all worktrees and linked indexes. The external HOME and XDG paths hold provider and package caches, including `.codex` and `.npm`. The audit found no external checkout-cache, profile database or Anton seed marker. One volume per route supports this matched capacity comparison. The greater-than-10× results apply to this scoped Apple-tool protocol. The Homebrew setup remains a guarded fallback with zero source sharing. [Live accounting audit](live-accounting.json)

The explicit warm command took 5.23 s wall and 3.43 s child CPU for the candidate, and 1.46 s wall and 0.90 s child CPU for exact-only. These are recorded samples from overlapping host work. The candidate still creates a fresh Git payload transiently. The retained capacity result establishes no device-write reduction.

## Guard coverage

The experimental patch preserves the prior byte and metadata validation, APFS ownership and mode rules, metadata rejection and rollback. It widens the cold-warm admission bounds to 8,192 Git rows, 8,192 regular candidates, 128 MiB attempted, 4 KiB to 16 MiB per file and a ten-second check deadline. Git still writes the fresh oracle and a `read-tree` index with empty stat data. The APFS candidate only substitutes validated private seed entries. [Patch against ca43300b](integration.patch)

Thirteen tests executed successfully with metadata-clean test executables. They covered native ACL, xattrs, dirty bytes, concurrent writes, unsafe paths, exact seed modes and five writable timestamps, rollback, flags and the compressed resource-fork fixture. Five clean-donor tests failed with provenance-bearing test executables. The bytes of each executable were preserved by the private `/bin/cp -X` control. No file metadata in the workload was changed to enable a match. [Native tests](native-tests.log) · [Provenance-bearing tests](provenance-tests.log)

## Interrupted warm recovery

The measured binary used an independent scratch directory that could outlive a killed warmer. A separate, unbenchmarked follow-up puts scratch beside the seed tree inside the marked attempt. Resume unlinks its known disposable names and only clears an immutable bit on an owned, regular, single-link inode. A caught SIGKILL left a 6,018-byte candidate in each of three fixture runs. Retrying reclaimed the regular and immutable candidates. An injected immutable hardlink to a file outside the attempt retained its flag and inode, and warm recovered after the test removed that hardlink. The 40-checkout capacity results use the original measured patch. The recovery build separately passed two packaged T3 hits and edit/restore with the same 3,343 source matches. [Recovery follow-up](recovery.patch) · [Interruption harness](recovery.py) · [Recovery results](recovery.json) · [Recovery-build smoke](recovery-apple-smoke.json)

## Background launchd smoke

A disposable launchd job ran the hardened candidate's ordinary `maintain` command once after a registered repository's first native miss. The clean-executor run shared all 12 public fixture files, totaling 191,180 logical bytes, from source to seed and repeat checkout. The byte-identical executable carrying `com.apple.provenance` produced a seed with that attribute on the inspected file and shared zero files with the clean source. Both runs had one confirmed repeat cache hit, 12 correct seed clone IDs, and a passing Git edit, isolation and restore check. Each test unloaded and verified removal of only its disposable job. [Aggregate evidence](launchd-smoke.json) · [Runner](launchd_smoke.py)

## Provenance equality probe

With Homebrew Git 2.55.0, we compared the existing attribute on 64 deterministic size-qualified files across fresh Git source, Git's private checkout oracle, and an APFS clone of the source. All 192 attributes were present and readable. All 64 triples matched byte for byte, and no other xattrs were observed on these files. The probe retained only counts and left the attribute and donor policy intact. [Aggregate evidence](provenance-probe.json) · [Runner](provenance_probe.py)

## Reproduction

Use the packaged T3 .5399 build and the published fixture from the prepared run. Make separate copies of Anton RC4 at `ca43300bcec8f8c72829fcc3ee4c5fbdb619318e`. Apply `integration.patch` to the candidate, then run `cargo build --release --locked` in each source directory. Make a private byte-identical copy of each resulting executable with `/bin/cp -X` for the Apple control. Pass the expected SHA-256 of the specific candidate or exact executable on each invocation. Use a fresh output path and private scratch directory for every trial. [Packaged and fixture inputs](../checkout-macos-rc3/forty/README.md)

```sh
/usr/bin/python3 bench/results/apfs-source-rc4/capacity.py \
  --t3 "$T3_BIN" --t3-archive "$T3_ARCHIVE" \
  --anton "$ANTON_BIN" --anton-sha256 "$ANTON_SHA256" \
  --fixture "$FIXTURE" --fixture-bundle "$BUNDLE" \
  --scratch "$SCRATCH" --output "$OUTPUT" \
  --node /opt/homebrew/bin/node \
  --path /usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin \
  --primary-group --external-home
```

For the Homebrew repeat, use `/opt/homebrew/bin/python3`, put `/opt/homebrew/bin` first in `--path`, use the regular locally built executable, and add `--checkouts 2`. Use `--arm stock` for stock and `--arm builtin` for the built-in cache. The runner has no package or production install step. T3's profile, the fixture, Git metadata, the whole seed cache and worktrees stay on the disposable volume. The measured figure is container used bytes after shutdown and detach/reattach, less the remounted empty volume. HOME, XDG and the host's tools and disk-image backing metadata are outside the volume. The runner records CPU and elapsed preparation time with normal OS caching. These trials overlapped independent host work. Timing is descriptive, and physical device reads and writes were not captured.

The interrupted-warm correction and source-sharing implementation are available together on the [experimental source branch](https://github.com/MrFruitDude/anton-worktrees/tree/experiment/apfs-source-seed). The [cold-on-demand trial](../checkout-macos-rc3/forty/isolated-home/README.md) gives a separate stock comparison under the Homebrew toolchain.
