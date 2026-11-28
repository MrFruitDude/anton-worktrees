# T3 public source worktree corpus

## Results

| Metric | RC1 stock worker | Sparse-aware worker |
|---|---:|---:|
| Native Git add setup, 12 linked worktrees | 50.47 s | 36.55 s |
| Background passes to drain queue | 198 | 36 |
| File rows checked | 404669 | 71943 |
| Worker wall time | 96.07 s | 79.14 s |
| Worker user + system CPU | 24.71 s | 14.85 s |
| Tracked payload unique extents, before | 1,576,071,168 | 1,576,071,168 |
| Tracked payload unique extents, after | 157,655,040 | 157,655,040 |
| Tracked extent reduction | 9.99696x | 9.99696x |
| Whole fixture extents after, including Git objects and worker state | 669,118,464 | 426,680,320 |

The sparse-aware arm checked 82.2% fewer rows and used 39.9% less worker CPU. Its worker wall time was 17.6% lower, but median host I/O pressure differed between runs (36.71% for RC1 and 19.79% for the patch), so treat the wall-time difference as a shared-host result, not an isolated latency claim. Both arms shared the same tracked extents and accepted the same bytes. The measured tracked extent reduction is **9.99696x**, just below a strict 10.0x goal. Do not round this up to 10x.

## Scope and checks

Pinned public T3 commit [`c48413adf9ccba9aace252012155bdc8e99b9e5a`](https://github.com/pingdotgg/t3code/commit/c48413adf9ccba9aace252012155bdc8e99b9e5a). The full pinned tree contains 440,196,139 logical blob bytes. To stay below the 4 GiB fixture cap, worktrees used a sparse profile of `packages`, `apps/web/src`, `apps/server/src`, and `apps/desktop/src` (113,277,429 bytes by tree metadata). Git cone checkout also materialized ancestor-level files; the measured base checkout contained 114,505,954 logical bytes. This is not a full-project checkout.

The test used a non-shallow Git partial clone and 12 linked worktrees plus the pinned base on Btrfs, with compression disabled before populating the disposable fixture. The 13 checkouts contain 12 unique heads; one linked worktree is at the pinned base head, and 11 are older first-parent revisions. All worktrees started clean and remained clean. Git blob IDs and retained SHA-256 hashes matched the indexes after maintenance. The worker reported 13 worktrees on every pass. A one-byte append changed one worktree while its source and peer stayed unchanged; the file was restored cleanly.

FIEMAP measured unique unencoded non-inline data extents. Compressed or unsupported extents skipped: zero. Inline extents excluded: about 20.8k. Filesystem metadata and directory metadata are not in the tracked payload denominator. Whole-fixture counts include shared Git objects, the Strata state database, and worktree metadata. The selected profile materialized zero symlinks; the pinned full tree has 18 outside this profile, so this corpus does not establish actual T3 symlink behavior.

Maintenance required 198 stock passes and 36 sparse-aware passes. The host had shared I/O pressure during both runs; phase-level CPU, load and PSI samples are in the raw JSON. No fixture-scoped physical disk read/write byte counter was available, so this trial does not claim a measured physical I/O reduction.

## Raw results

The 6,288 distinct Git blobs also provide an independent check on how much duplication remains after identical-file sharing. Using a model that charges a full 4 KiB block for each file tail, identical files at the same path need 164,212,736 bytes. Sharing equal blocks at the same path and offset across revisions lowers that to 146,071,552 bytes. Allowing reuse across all paths and offsets saves just 135,168 more bytes in this model. The largest opportunities are locale JSON files that changed between commits. Real Btrfs allocation also depends on inline files, extent layout and metadata. [Block counts and ten largest opportunities](t3-corpus-block-reuse.json) · [Recompute from the verified public blobs](../corpus_block_reuse.py)

- [RC1 raw JSON, deterministic gzip](t3-source-corpus-linux-btrfs.json.gz)
- [Sparse-aware raw JSON, deterministic gzip](t3-source-corpus-linux-btrfs-sparse-aware.json.gz)
- [Aggregate JSON](t3-source-corpus-summary.json)

## Reproduce

Use the same pinned public commit, Git version, sparse paths, and two frozen binary builds. The temporary fixture must be on Btrfs with at least 4 GiB available. The runner uses `nice 15` and idle I/O priority, deletes its fixture by default, and writes normalized output. Write uncompressed JSON outside the repository, then gzip without a filename or timestamp:

RC1:

```sh
python3 bench/t3_source_corpus.py \
  --binary /path/to/rc1-binary \
  --worker-label "RC1" \
  --scratch /path/on/btrfs \
  --output /tmp/t3-source-corpus-rc1.json
gzip -n -9 -c /tmp/t3-source-corpus-rc1.json > bench/results/t3-source-corpus-linux-btrfs.json.gz
```

Repeat with the frozen sparse-aware binary, changing only the binary, label, and output names:

```sh
python3 bench/t3_source_corpus.py \
  --binary /path/to/sparse-aware-binary \
  --worker-label "00d06ef sparse-aware patch" \
  --scratch /path/on/btrfs \
  --output /tmp/t3-source-corpus-sparse-aware.json
gzip -n -9 -c /tmp/t3-source-corpus-sparse-aware.json > bench/results/t3-source-corpus-linux-btrfs-sparse-aware.json.gz
```

The measured binary hashes are in the aggregate and raw JSON.
