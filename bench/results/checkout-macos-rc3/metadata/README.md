# APFS checkout metadata control

On macOS 27.2.1 (26B131, arm64), clearing the user-immutable flag and refreshing all three timestamps added **0 retained bytes** to 10 APFS directory clones. Every clone retained all 6,001 seed clone IDs and reported zero private data-stream bytes.

| APFS container occupancy | Sealed clones, before and after update | Sealed seed, immediate update | Unsealed clone control |
| --- | ---: | ---: | ---: |
| Seed only | 138,760,192 B | 138,760,192 B | 138,760,192 B |
| 10 clones | 156,819,456 B | 156,807,168 B | 156,811,264 B |
| After repeat remount | 156,819,456 B | 156,807,168 B | 156,811,264 B |
| After 10 metadata updates and repeat remount | 156,819,456 B | | |
| Growth over seed | 18,059,264 B | 18,046,976 B | 18,051,072 B |

Immediate updates landed within one 4 KiB block of the unsealed clone control. The experiment found no retained storage cost from the timestamp and flag updates at the scale of the 40-worktree capacity gap.

The fixture was the benchmark's known Git tree. A fresh local clone on each disposable ownership-enabled APFS sparse image supplied the seed, with its Git admin removed. Each tree contained 6,001 regular files totaling 114,354,961 logical bytes and 400 directories including its root. The probe used the same Darwin `clonefile` flags and the same packed `setattrlist` fields as RC3, with one time per checkout and children stamped before their parent. It synced, detached, and reattached the image before reading APFS container occupied bytes. The staged run measured control remounts and the effect of full readback before mutation. Each run verified the exact file bytes, modes, seed clone IDs, and applicable timestamps and flags. The separate images varied slightly in container occupancy. The probe held the directory-clone operation constant and exercised filesystem metadata without the T3 service or Git worktree registration.

[Probe](run.py) · [Staged raw](raw.json) · [Immediate raw](fresh-immediate.json) · [Unsealed raw](fresh-unsealed.json)

## Native checkout attribution

The same packaged T3 and Anton builds ran 10 prepared-cache checkouts per route. Each fresh image contained the source, T3 profile, cache and worktrees. The first pair also carried the private runtime home on the image. The second placed that home in private scratch outside the image. Both retained the same XDG and T3 profile paths on the image. The MacBook also hosted another independent experiment during the repeat. This comparison uses measured occupancy and file counts.

After the measured server exited, the runner synced and remounted before each measurement. It removed the 10 linked Git indexes, removed the 10 checkout directories while retaining worktree registrations and branch refs, then pruned the stale registrations and deleted the test branches. Differences between consecutive measurements show what each removal reclaimed on that image. They include APFS filesystem accounting for the removal. The inventory reports file allocation, logical file bytes, distinct SHA-256 content among one representative per clone ID, clone IDs, private data-stream bytes, clone reference counts and xattrs per area.

### Runtime home on the image

| Bytes | T3 built-in | Anton RC3 |
| --- | ---: | ---: |
| Gross growth after priming | 134,668,288 | 31,662,080 |
| Reclaimed by linked index unlink | 7,335,936 | 7,331,840 |
| Reclaimed by checkout directory removal | 22,364,160 | 22,441,984 |
| Reclaimed by Git admin and branch cleanup | 290,816 | 331,776 |
| Remaining growth after all removals | 104,677,376 | 1,556,480 |
| Growth in runtime home regular-file allocation | 99,815,424 | 65,536 |

The built-in home grew mainly under `.codex/.tmp/plugins` and `.codex/.tmp/plugins-clone-*`, with a smaller npm cache. The raw inventory records whole-home totals for this pair. The index and checkout removal together reclaimed 29.70 MB for built-in and 29.77 MB for Anton. This establishes runtime home writes as a confound for comparisons that include the private home on the image. The older 40-tree records lack per-directory home inventory. Their exact gap remains unassigned. [Contained-home raw](native-contained-home.json)

### Runtime home outside the image

| Bytes | T3 built-in | Anton RC3 |
| --- | ---: | ---: |
| Prepared container occupancy | 323,137,536 | 323,149,824 |
| Final container occupancy | 354,553,856 | 354,951,168 |
| Gross growth after priming | 31,416,320 | 31,801,344 |
| Reclaimed by linked index unlink | 7,335,936 | 7,331,840 |
| Reclaimed by checkout directory removal | 22,278,144 | 22,683,648 |
| Reclaimed by Git admin and branch cleanup | 294,912 | 327,680 |
| Remaining growth after all removals | 1,507,328 | 1,458,176 |
| Excluded home regular-file allocation at final readback | 233,545,728 | 107,040,768 |
| Excluded home regular-file growth during the measured creates | 99,995,648 | 20,480 |

The two routes differed by 385,024 B (1.23%) in remounted growth across 10 creates. They differed by 401,408 B in the bytes reclaimed by index and checkout directory removal. Both had 10 clean Git worktrees on distinct branches at the pinned commit, all 60,010 tracked-file clone IDs matching the cache, and 7,331,840 B allocated across their 10 linked Git indexes. Each route's checkout directory group had 40,960 B of private file streams and 64,020 `com.apple.provenance` xattrs. The external home grew by about 100 MB in the built-in route again, almost entirely under `.codex`. These small-sample measurements establish the scale of the difference under isolated accounting. [Isolated-home raw](native-isolated-home.json)

### Reproduce native attribution

In a disposable copy, apply the [prepared baseline patch](../forty/prepared/capacity.patch), copy `forty/capacity.py` to `forty/prepared_capacity.py`, then apply [the attribution patch](attribution.patch). Add this directory alongside the original benchmark helper directories on `PYTHONPATH` so the runner can import [the attribution helper](attribution.py). Use the [original runner flags and inputs](../forty/README.md) with the new entry point and a fresh output path. Pass `--isolate-home` to put the private home outside the measured image.

Public metadata-probe records replace the temporary mount path and local account name with placeholders. Numeric observations are unchanged.
