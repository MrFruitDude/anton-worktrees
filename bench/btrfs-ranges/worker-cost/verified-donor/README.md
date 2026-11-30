# Verified reflink donor for Btrfs seed construction

The candidate tries a whole-file Btrfs reflink into the private RC7 seed before Git writes the corresponding file. It opens the mutable source with RC7’s pinned, no-symlink, same-mount resolver and hashes the private clone as `blob <length>\0<payload>`. An absent, dirty, sparse, ineligible or unsuccessfully cloned donor goes through Git’s batched `checkout-index --stdin -z`. The target mode comes from the tree. The native private index, input reinspection, sealing and publication are still RC7’s.

The first attribute policy rejected every path with any attribute and admitted **0 of 6,001** T3 paths. The fixture’s root rules set `text=auto eol=lf` on all 6,001 paths, including 14 with an additional `linguist-generated` attribute. The measured policy admits an otherwise eligible path with no attributes, or with exactly `text=auto eol=lf` and no carriage returns in the staged payload. It delegates all other attributes and delegates the entire seed if effective `core.autocrlf` is enabled or `core.eol` is set. Stage-0 entries are resolved by RC7’s `read-tree`, and attributes are read from that private index. Git documents that `eol=lf` preserves the index’s line endings on checkout. [Git attributes](https://git-scm.com/docs/gitattributes)

This research variant considers SHA-1 regular non-executable files of 4 KiB through 16 MiB, up to 10,000 tree rows and 128 MiB of clone attempts. It stops starting new clone attempts after two seconds. It preserves Git’s mode through the private file creation umask. The limits and assumptions are specific to this experiment.

## Reproduce

The runner needs a Linux x86-64 host with KVM, QEMU, BIOS directory, a kernel with built-in virtio, ext4 and Btrfs support, and the pinned public T3 fixture bundle. It stages the host’s Git, Python and their shared libraries into a private guest. Application source changes go in a scratch checkout.

```sh
evidence="$PWD/bench/btrfs-ranges/worker-cost/verified-donor"
scratch=$(mktemp -d "${BENCH_SCRATCH:-/mnt/data}/verified-donor.XXXXXXXX")
mkdir "$scratch/source" "$scratch/tmp"
git archive v0.2.0-rc.7 src Cargo.toml Cargo.lock | tar -x -C "$scratch/source"
(cd "$scratch/source" && git apply "$evidence/candidate.patch")
TMPDIR="$scratch/tmp" cargo build --locked --release \
  --manifest-path "$scratch/source/Cargo.toml"
TMPDIR="$scratch/tmp" PYTHONDONTWRITEBYTECODE=1 python3 "$evidence/run.py" \
  --bundle "$BUNDLE" --release "$RC7_BINARY" \
  --binary "$scratch/source/target/release/strata-worktrees" \
  --qemu "$QEMU" --bios-dir "$QEMU_BIOS" --kernel "$KERNEL" \
  --parent "$scratch" --output "$scratch/results.json"
```

Use the Linux x86-64 GNU release binary. The runner verifies its SHA-256 and the public bundle’s SHA-256, checkout commit and tree. [RC7 release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/v0.2.0-rc.7) · [Fixture provenance](../../aligned-git-pack/public-corpus/README.md)

The comparison starts with a fresh two-vCPU networkless guest and a fresh Btrfs volume mounted with `compress=zstd:3` for every arm. Timing starts after native bundle clone and RC7 registration. `warm` is the foreground CLI call including reflink verification, plus a separately reported flush. CPU is the test process and reaped descendants before the flush. Device I/O comes from the dedicated guest’s `/sys/block/vdb/stat` and includes filesystem metadata and flushes. Retained allocation is Btrfs data, metadata and system `disk_used` above the empty-volume sample, including the source, its Git objects, the sealed seed and one linked checkout. The native oracle worktree and later checks run after the final sample.

## Unvalidated result

The two reversed pairs show a storage and write-I/O improvement at a latency and read-I/O cost. Times and I/O sizes below are rounded. Whole-volume results include the metadata allocation profile.

| Pair and arm | Warm wall | Warm CPU | Warm device read / write | Warm + linked checkout and first status, flushed | Whole-volume retained |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 · released RC7 | 1.50 s | 0.72 s | 0.00 / 56.50 MB | 4.67 s | 152.67 MB |
| 1 · verified donor | 2.33 s | 1.17 s | 42.06 / 27.90 MB | 4.85 s | 123.88 MB |
| 2 · verified donor | 3.33 s | 1.32 s | 32.96 / 35.60 MB | 6.67 s | 131.49 MB |
| 2 · released RC7 | 2.14 s | 0.75 s | 0.00 / 56.63 MB | 5.31 s | 152.80 MB |

The candidate retained **21.31–28.78 MB less** and wrote **21.03–28.60 MB fewer** bytes in warm. It was **0.83–1.19 s slower** in warm and **0.18–1.36 s slower** through the linked checkout, its first clean status and the flush. It verified 2,288 and 3,313 paths, totaling 67.72 and 91.79 MB of file data. A separate native `git cat-file --batch` pass decompressed and hashed each accepted OID in 0.32–0.41 s after checkout. That pass used the resulting guest cache and did not protect the earlier seed publication.

All four sealed seeds and actual seed hits matched an independent native checkout on 6,001 paths, stage entries, and Git blob contents. Strict fsck passed on the public bundle. The source and seed had identical FIEMAP address tuples for 173–219 of the candidate’s regular files of at least 64 KiB, versus zero in RC7. FIEMAP lengths on encoded extents were used only to match tuples. Capacity is the whole Btrfs volume’s accounting.

The independent guard fixture covered a same-length dirty source, missing workfile, sparse and symlink replacements, executable mode, root and nested CRLF conversion, an identity LF file, a raw CRLF blob, binary data, `core.autocrlf` and `core.eol`. The modified linked checkout detected an edit even after its mtime was restored, and the peers stayed unchanged.

The unvalidated patch **published a seed when the expected loose Git blob had been deleted** but its matching donor remained. Released RC7 refused to warm that repository. The detached native object check reported the missing object. The private reflink hash proves the new file’s bytes and leaves Git’s object availability unverified. Keep this patch outside shipping. [Raw pairs and controls](results.json)

## Checked variant

Apply `checked.patch` on top of `candidate.patch`, rebuild the scratch binary, and repeat the command above with `--checked` and a separate output filename. The second patch requires native Git to decode each unique accepted OID via `cat-file --batch` before publishing the seed. It verifies the framed hash in bounded buffers, enforces the clone limits on the decoded stream, and waits for a successful child exit. The private seed stage is discarded if validation fails.

| Arm | Warm wall | Warm CPU | Warm device read / write | Warm + linked checkout and first status, flushed | Whole-volume retained |
| --- | ---: | ---: | ---: | ---: | ---: |
| Released RC7 | 1.48 s | 0.76 s | 0.00 / 56.53 MB | 4.34 s | 152.80 MB |
| Checked donor | 2.42 s | 1.48 s | 42.06 / 28.00 MB | 5.01 s | 124.05 MB |

The checked pair accepted 3,313 paths and retained **28.75 MB less**, with a **0.68 s** increase through the flushed linked checkout and status. The run rejected both the missing loose blob and a valid zlib stream containing the wrong bytes at the expected object pathname. Neither error published a seed. The wrong-hash control also checked that no staged tree remained. The healthy corpus passed the full native checkout comparison and strict fsck. This is one checked pair on the same fixed corpus. The comparison includes real package versus local candidate code generation, filesystem and cache state, and foreground validation cost. [Raw checked pair and controls](checked.json)

The checked prototype establishes a Btrfs storage tradeoff for a fixed healthy SHA-1 fixture. It has no release or production changes. SHA-256 repositories, object-store changes during validation, concurrent configuration or worktree mutation, and unusual permissions or mount configurations were outside this qualification.

[Comparing the native object stream to the cloned donor](fused/README.md) measures a second verification strategy and includes a size-changing edit control.
