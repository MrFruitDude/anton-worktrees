# Verifying a checkout against Anton’s existing seed

Anton’s released macOS seed verified all 6,001 tracked files in a new worktree after the release adapter applied checkout timestamps and permissions. A fresh Git file-monitor token attached to the verified checkout eliminated its first content scan on both Macs. Keeping the monitor alive across T3 subprocesses determined whether T3 could use the result. The [packaged T3 comparison](rpc/README.md) measures the full checkout and first status.

## Standalone Git

Each host ran three rotations of three routes on fresh worktrees of the same public 114,354,961-byte source fixture. The tool ran Git’s exact foreground refresh command. Values are medians in milliseconds. Handoff time includes acquiring a Git token, checking APFS metadata and installing the index.

| Host | Released Anton refresh | Monitor enabled, ordinary index | Verified handoff | Refresh after handoff |
| --- | ---: | ---: | ---: | ---: |
| Mac mini, Git 2.52.0 | 1,256 | 1,275 | 117 | 15 |
| MacBook Pro, Git 2.55.0 | 1,092 | 1,121 | 109 | 14 |

Git scanned 6,001 files with either control and zero after handoff in every timed repetition. Independently hashing the sealed seed once against all Git blobs took 272 ms on the mini and 268 ms on the MacBook. The repeat path reads file metadata and Git’s index. This experiment measured elapsed time and Git’s scan counters. Physical device I/O and CPU were outside its scope. [Mac mini data](mini.json) · [MacBook data](macbook.json)

## Protocol and edit checks

The downloaded alpha.4 binary creates the checkout. Its private seed index has blank file statistics. The harness checks that index against its SHA-256 receipt, the requested Git tree and the seed’s file bytes and executable modes. During handoff it holds the released cache lock in shared mode, checks the sealed root’s device and inode, and requires the active index to match the certified seed index byte for byte.

Under Git’s index writer lock, the harness obtains a fresh token from that worktree’s built-in monitor. The Rust verifier checks each destination’s APFS volume, clone ID, data generation, size and executable bit against the sealed seed. On success it appends the monitor extension to the original index and recomputes the Git checksum. The file-stat fields stay blank. A failed proof leaves Git’s original index in place. No second copy of the seed is required. [APFS verifier and refusal conditions](../README.md) · [Token format and issuer](../../monitor-app/bootstrap_index.py)

Each Mac detected seven same-size edits with the exact mtime restored. The controls cover ordinary settings, two later Git configuration overrides, a change before proof, a change between proof and index publication, a disabled monitor, and a stopped daemon. The pre-proof change caused exactly one path to decline and prevented index publication. The released cache-clear command refused while the reader held the lease. A second full content check confirmed the seed’s bytes and executable modes after all trials.

The protocol here covers a trusted private seed and the tested ordinary SHA-1 v2 indexes and regular files. Git configuration is confined to disposable profiles. Permanent event loss, daemon crashes during publication, filesystem remounts and broader repository layouts require further qualification.

## Reproduce

Use Apple Silicon APFS, Homebrew Git, Python 3, the [alpha.4 archive and checksum](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.3.0-alpha.4) and the [public fixture builder](../../../results/checkout-macos-rc2/harness/build_t3_fixture.py). A fixture repository or Git bundle with branch `main` works.

```sh
study="$PWD/bench/t3-cache-metadata/clone-proof/anton-seed"
work=$(mktemp -d)
rustc --edition=2021 -O "$study/../proof.rs" -o "$work/proof"
python3 "$study/run.py" --anton "$ANTON" --fixture "$FIXTURE" \
  --proof "$work/proof" --output "$work/standalone.json"
```
