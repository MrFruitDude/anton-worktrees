# Net capacity after two managed closes

![Ext4 allocated capacity for native files, all generations retained, and only the active generation](capacity.png)

| Retention policy | Allocated bytes | MiB | Reduction versus native |
| --- | ---: | ---: | ---: |
| Four native target files | 63,197,184 | 60.27 | |
| Latest mounted, both predecessors retained | 36,048,896 | 34.38 | 43.0% |
| Latest mounted, predecessors retired | 4,341,760 | 4.14 | 93.1% |

Keeping both rollback generations added 31,707,136 B (30.24 MiB). Their two native OverlayFS copy-ups accounted for 31,563,776 B of that difference. Both rollback paths restarted successfully before retirement. The current-only run then remounted the latest generation after physically removing the two disposable predecessor stores. The lower and merged hashes matched the two cumulative edits. Retiring the predecessors removed the tested rollback paths. The table shows the final of three runs. Its byte-identical archive occupied 4 KiB more than in the other two runs, and the allocation released by retirement stayed identical. [Raw allocation breakdown, digests and tool hashes](linux-result.json)

An unsupported addition exercised the fallback separately. A 4 KiB payload held two hardlink names. The fallback receipt reused the active checkpoint and writable layer. Both names reopened with matching bytes and the same inode. Counting that inode once, the fallback store occupied 4,366,336 B including the extra receipt and directories.

## Measurement boundary

This uses the same four target paths and real 15,778,882-byte release Rust library as the [packaged T3 lifecycle test](../t3-terminal/README.md). Native copies occupy four distinct ext4 inodes. Two separate sessions each rewrote a 12-byte archive header field and changed ordinary metadata in one library. Each session closed normally, yielding a 183-byte first checkpoint and a 290-byte cumulative checkpoint. The retention experiment uses the Linux tools directly.

Measurements sum `st_blocks × 512` once per device and inode after syncing backing files and directories. The managed totals include the base archive and metadata, checkpoint sidecars, receipts and their seals, mountpoint directories, writable uppers, and OverlayFS workdirs. The mounted view's projected entries are represented by backing allocation. Source copies and test logs are outside both measured stores. Git metadata, memory, and filesystem-wide journal and inode-table overhead are outside the boundary. Four byte-identical libraries and two sparse changes favor archive deduplication. These totals apply to this ext4 fixture.

## Reproduce

Use the original Cargo inventory, the indexed archive writer, and generation-aware checkpoint tools. Use disposable ext4 scratch with FUSE, OverlayFS, and unprivileged namespaces enabled.

```sh
python3 -B verify.py --inventory "$INVENTORY" --writer "$ARCHIVE_WRITER" \
  --packer "$CHECKPOINT_PACKER" --mount "$CHECKPOINT_MOUNT" \
  --scratch "$SCRATCH" --output linux-result-new.json
python3 -B plot.py --input linux-result-new.json --output capacity.png
```
