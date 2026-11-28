# APFS seed reuse across revisions

A private APFS clone of a sealed Anton seed can produce a second Git-correct seed. On four revisions with three linked worktrees each, the corrected Rust prototype reduced final whole-volume allocation from **97.05 to 49.03 MiB**. Both paired trials produced the same allocations.

![Physical blocks for the two changed files across twelve worktrees](changed-files.png)

In a separate matched run inside packaged T3, each revision's first checkout was cold. Whole-volume storage fell **5.4% and 5.9%** in two pairs and device writes rose about 14%. Both arms included the application, its cache, the twelve checkouts and Git metadata. [Cold first-checkout comparison](holdout/README.md)

A later prototype streams changed Git objects directly into the private clone. With each revision starting cold, it used 6% less disk and issued 7% fewer device write bytes than native T3. Reads rose from 101 to 287 MiB, and all twelve requests plus cache preparation took 6.86 seconds versus 4.10 seconds. [Streaming code and matched packaged-app runs](streaming/README.md)

## Changes of path, type and mode

| Four warms and twelve creates | Exact seed per revision | Reuse previous seed |
|---|---:|---:|
| Four warms, wall / CPU seconds | 0.361 / 0.355 | 0.457 / 0.444 |
| Twelve creates, wall / CPU seconds | 1.178 / 1.164 | 1.319 / 1.326 |
| After edits, MiB over empty APFS image | 97.05 | 49.03 |

Each arm started with the same synthetic repository and kept all four seeds. Every target contained 16 MiB of stable binary assets plus small tracked paths. The three transitions included removal, rename, executable-mode changes, retargeted symlinks, a file changing to a directory and then a symlink, and a same-length content change. A separate run verified that all 33 unchanged entries kept their inode, mtime and ctime across Git's update at each transition. The surrounding clone and seal still walk the whole tree. [Paired observations](final-results.json)

The prototype uses Anton's existing lock, checkout identity, APFS clone and atomic publication. It resolves the older seed under the same repository and Git configuration. Only the private clone becomes writable. Git applies a two-tree `read-tree --reset -u OLD NEW` against a temporary copy of the donor index. A fresh `read-tree NEW` creates the separate index that Anton publishes. The delivered index matched Git's blank-stat index byte for byte. All 24 timed adjacent checkouts matched stock Git for file bytes, paths and types, symlink text, mode, owner, group, flags, ACLs, extended attributes and logical index entries. A same-size edit with restored mtime and an unrelated staged edit matched native status and both staged and unstaged diffs.

Two corrections mattered. The first build inherited APFS creation times, and reading the donor checksum updated its access time on a default mount. The corrected build clones the index and checksum into private staging before reading them. It sets creation, modification and access times on each unsealed clone without following symlinks. The default-mount probe verified stable donor stat fields including access times, fresh public timestamps for the sampled file, directory and symlink, and an intact external symlink target. A change to attributes that converted a stable blob from CRLF to LF was refused and an explicit full warm produced the correct bytes. A case-only rename was also refused. [Initial observation](initial-safety.json) · [Corrected probe](final-safety.json)

## Changed files

Two runs per method on the same four revisions. Values are means. Times below are seconds, sizes and writes are MiB.

| Method | Whole volume after edits | Unique blocks for both changed files¹ | Four warms, wall / CPU | Twelve creates, wall / CPU | Device writes, warm + create |
|---|---:|---:|---:|---:|---:|
| Anton exact | 153.64 | 49.80 | 0.426 / 0.407 | 1.092 / 1.086 | 104.91 |
| Anton adjacent, Git replaces each changed file | 105.57 | 49.80 | 0.482 / 0.464 | 1.233 / 1.230 | 56.90 |
| Anton adjacent, patch changed pages | **75.89** | **20.13** | 0.536 / 0.481 | 1.255 / 1.260 | 57.25 |
| Packaged T3, native cache enabled | 194.41 | 119.53 | Overlaps creation | See RPC scope below | 148.48 |

¹ Union of physical blocks occupied by these two working files in the source, all cached seeds and all twelve worktrees. Git objects and other files are included in whole-volume measurements. The T3 arm also contains its application profile. The two-file column gives the comparison with the same accounting scope in all arms. Page patching saved **29.68 MiB** against whole-file replacement. Warm-phase device writes **increased from 56.12 to 56.45 MiB**. [Exact](pages-exact.json) · [Adjacent and page-patched](pages-isolated.json)

The second fixture adds a valid npm-format lockfile with 16,384 packages (4,145,218 bytes) and an uncompressed RGB texture (6,291,473 bytes). The base revision has three sibling commits. We compare each sibling with the last sealed revision, including two non-parent transitions. Each transition changes two fixed-width version fields and two short pixel runs, including one run across a 4 KiB boundary. Each revision gets three writable linked worktrees and independent staged and unstaged edits.

The optional Rust patch reserves a private APFS clone of each selected previous file. Git writes the complete target file into its normal staging tree. The prototype compares 4 KiB chunks, combines adjacent changed chunks and writes those runs into the reserved clone. It rereads and compares the whole candidate with Git's bytes, copies and checks the target timestamps, validates mode, owner, group, type, flags, link count, size, ACL and xattrs for the supported files, then renames the verified file inside unpublished staging. Nothing replaces a visible worktree inode. Dense changes, size changes and mode flips kept Git's materialized files in the negative-control fixture. [Negative controls](page-fallback.json)

Each transition patched **20 KiB in four runs** across both files. On the three transitions, respectively, **2,534, 2,534 and 2,530 of 2,550** 4 KiB logical offsets still mapped to the same physical disk-image offsets as the prior revision. Whole-file replacement shared zero such offsets in both files on every transition. The measurement used Darwin `F_LOG2PHYS_EXT` and checked independent-copy, full-clone and partial-write controls. A single 4 KiB test write privatized 16 KiB on this host. The benchmark separately verified all final bytes. Repeating with simultaneous renames, removals, mode flips and directory/symlink changes gave 105.61 MiB for whole-file replacement and 75.95 MiB for the page variant. [Mixed-change pairs](page-results.json)

## T3

Upstream T3 fingerprints the checkout, clones a compatible cached tree, verifies and rewrites index stat data, then uses `read-tree -m -u` to move a checkout across trees. It can reuse a compatible entry directly for a new worktree and suppresses a new background cache build for changes below 500 paths. Anton uses four separately sealed revision bundles and exact-key worktree creation in this experiment. [Pinned T3 implementation](https://github.com/pingdotgg/t3code/blob/4c72563d949f4aa022c7b10e5c2fea3464e17a9d/apps/server/src/vcs/worktreeCheckoutCache.ts#L535-L617) · [T3 background-build policy](https://github.com/pingdotgg/t3code/blob/4c72563d949f4aa022c7b10e5c2fea3464e17a9d/apps/server/src/vcs/worktreeCheckoutCache.ts#L718-L782)

A fresh, loopback-only packaged T3 server (`0.1.14-nightly.20261127.5345`) used its native cache on the same four Git revisions. The first checkout was cold. Every one of the next eleven shared all 32 unchanged binary assets with the published cache, verified by APFS clone IDs. The changed lockfile and texture shared zero physical offsets across adjacent revisions. All twelve worktrees matched the corresponding native Git content, stages and dirty diffs. The twelve client RPCs totaled 4.92 and 4.21 seconds. The measured server-lifetime CPU was 20.05 and 16.51 seconds. The different process boundaries preclude a real T3 latency comparison against the Rust CLI. [Native run 1](t3-isolated1.json) · [Native run 2](t3-isolated2.json)

## Measurement and limits

- macOS 27.0.1, arm64 Mac mini, Apple Git 2.54.0. Each arm got a fresh private APFS disk image. Final footprint is the container's allocated bytes after edits minus the empty container after remount. It includes the source, Git objects and admin data, every seed or cache, all twelve worktrees and filesystem metadata. T3's complete profile was on-image. Unrelated disposable HOME caches were off-image for the reported comparison.
- Rust timings sum the four warm subprocesses or twelve worktree creation subprocesses. CPU is child user plus system time, including waited-for Git descendants. Each pair ran sequentially and the second pair reversed order. Disk counters were sampled around warming and creation, after a volume-specific flush, from the image's own block driver. A forced 1 MiB write calibrated every arm. These are virtual-device writes. Physical SSD traffic was outside the test.
- T3's RPC includes Node transport and server work. Its background first warm overlaps creation. Its CPU measure covers the entire isolated server lifetime, session setup, RPC clients and device counter probes. The volume and per-file physical mapping are the direct comparison. This benchmark cannot rank the underlying checkout implementations by CPU across that process boundary.
- The page path handles same-path, same-mode regular files of equal length, 256 KiB through 16 MiB. It reserves at most eight files and 64 MiB per warm and keeps the Git oracle if more than one quarter of a file would change. The clone still requires a full Git materialization, two input reads, a full verification read and temporary space. Insertions that shift offsets and broadly rewritten binary formats have little opportunity under this rule.
- A separate retention patch protects the selected donor if it is the oldest of four bundles when a fifth is published. The retention probe verified that the full donor bundle survived unchanged, the next-oldest bundle was evicted, and the cap stayed at four. The timings above precede this isolated correction. [Retention patch](retain-donor.patch) · [Retention probe](retention.json)
- **Shipping remains unqualified.** Donor choice in the sibling test is supplied by the driver. Production needs a bounded compatible-donor policy, automatic full-warm recovery, and qualification of interruption, races with concurrent cleanup, low-disk behavior, diverse real repositories and other APFS versions. This proof conservatively refuses tree attributes, gitlinks, nonportable names and case aliases. The metadata proof covers ordinary Git-created files under the observed ownership and filesystem settings. Special flags, ACLs, xattrs, sparse/preallocated layouts and hostile same-user cache modification need separate coverage before widening eligibility.

## Reproduce

From the qualification folder on a Mac with APFS, Rust and Python 3, set `ANTON_SOURCE` to a readable Anton repository containing the pinned commit. Both patches apply to an exported, disposable copy. The benchmark creates and detaches its own disk images without installing Anton or starting a workstation service.

```sh
proof=$(pwd)
work=$(mktemp -d)
git -C "$ANTON_SOURCE" archive d5ba3332d14608cbfd5f58f8992c5ee53b002ea5 Cargo.toml Cargo.lock src | tar -x -C "$work"
cd "$work"
git apply "$proof/adjacent.patch"
cargo build --release --locked --bin qualify
python3 "$proof/bench.py" target/release/qualify adjacent-results.json
python3 "$proof/safety.py" target/release/qualify adjacent-safety.json
git apply "$proof/pages.patch"
cargo build --release --locked --bin qualify
python3 "$proof/pages.py" target/release/qualify changed-files.json
python3 "$proof/pages.py" target/release/qualify changed-files-exact.json --exact
python3 "$proof/pages.py" target/release/qualify mixed-files.json --mixed
python3 "$proof/page_fallback.py" target/release/qualify page-guards.json
python3 "$proof/t3_page.py" "$T3_BINARY" "$NODE_BINARY" native-t3.json
git apply "$proof/retain-donor.patch"
cargo build --release --locked --bin qualify
python3 "$proof/retain_test.py" target/release/qualify retention.json
```

The last command uses a supplied packaged T3 executable and Node with native WebSocket support. The scripts require the macOS `diskutil image attach` command and Python with Darwin filesystem metadata support.
