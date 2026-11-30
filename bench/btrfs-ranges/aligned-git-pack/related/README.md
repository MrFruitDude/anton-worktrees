# Same-path related revisions

`aligned-share --related PACK SPANS.tsv REPO` runs the ordinary exact-OID pass first. It then looks for mapped stage-0 blobs at the same relative path in another worktree. When several donors qualify, the lowest Git blob OID wins. Candidates must have the same indexed blob length and a dense, no-follow target of that actual length. The pack supplies the bytes. The Linux kernel compares each range before sharing it.

A whole-range mismatch can retry at most 16 pages of that span and 128 pages per destination. Retries run in kernel calls with at most 32 destination descriptors per call. The JSON retains exact-pass counts at the top level and reports related-pass counts separately. Related submitted bytes include both full-span and page attempts. Accepted bytes count only matching logical data.

A native Btrfs fixture held 40 worktrees, including 32 additional copies of revision B to cross the destination batch limit. All three revisions had the same asset length and different Git blob IDs. The test checked the actual physical destination mapping against the mapped pack.

| Related destination | Pages shared out of 180 |
| --- | ---: |
| Revision B | 175 |
| Revision C | 174 |
| Dirty revision B with two additional changed pages | 173 |
| Unrelated bytes in a tracked file | 0 |

The ordinary exact pass shared two files in 12 kernel calls and left B and C independent. The related pass submitted 31,367,168 bytes and accepted 25,075,712 bytes, including 3,571,712 bytes recovered by page retries. The wholly unrelated target reached the 128-page retry cap and skipped the remaining 52 pages. The symlink, short file and similar bytes at a different path stayed independent. When given two valid map donors in reverse order, the consumer still selected the lower OID, confirmed by C's physical extent addresses.

Native strict index-pack and fsck passed. The test rejected a wrong bound map and a valid map supplied with a different pack. Every asset kept its bytes, mode, mtime, inode and native Git status. A descriptor opened before sharing still read the expected bytes afterward. [Raw commands, counters and per-file checks](results.json)

## Reproduce

Use a private directory on 4 KiB Btrfs. Run from the `aligned-git-pack` directory.

```sh
cargo build --locked --release --bin aligned-pack --bin aligned-share
python3 related/run.py --writer target/release/aligned-pack \
  --consumer target/release/aligned-share --scratch "$SCRATCH" \
  --output "$SCRATCH/related.json"
```
