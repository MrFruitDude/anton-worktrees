# Stat cache and later Git config overrides

The original stat-refresh candidate produced one false-clean result on APFS where stock Git detected the same edit. On that managed checkout, the populated stat entry's file mtime was in the second before the Git index mtime. The later `core.trustctime=false` override allowed Git to skip comparing the edited bytes. The release candidate with blank initial stat fields detected all tested edits on both hosts.

Both hosts built the same Rust source snapshot in isolated target directories. Each paired trial created two real linked worktrees with the host's native Git and the Anton Git shim. A seed-hit trace confirmed that every managed creation took the native path. The fixture contained two small regular files and a symlink. It changed one byte in place and restored the watched file's exact mtime after its original ctime and index mtime seconds had passed. An explicit add staged only the other file. Read probes used `GIT_OPTIONAL_LOCKS=0`, so status did not refresh the index. Overrides applied only to commands after worktree creation.

## Original stat-refresh candidate

Counts show trials where status reported the watched edit after both the edit and the unrelated add. Detection was the same in the first post-edit status and the final status in each case.

| Filesystem | Later Git config | Stock, edit then add | Managed, edit then add | Stock, add then edit | Managed, add then edit |
| --- | --- | ---: | ---: | ---: | ---: |
| Btrfs | Default | 6/6 | 6/6 | 6/6 | 6/6 |
| Btrfs | `core.trustctime=false` | 6/6 | 6/6 | 0/6 | 0/6 |
| Btrfs | `core.checkStat=minimal` | 6/6 | 6/6 | 0/6 | 0/6 |
| APFS | Default | 8/8 | 8/8 | 8/8 | 8/8 |
| APFS | `core.trustctime=false` | 8/8 | 7/8 | 0/8 | 8/8 |
| APFS | `core.checkStat=minimal` | 8/8 | 8/8 | 0/8 | 8/8 |

- All 36 Btrfs managed trials populated the watched entry. Every initial Git index and watched mtime on Btrfs fell in the same second, so this sample did not exercise the initial cross-second layout there.
- One of 48 APFS managed trials populated the watched entry. In that pair, stock's mtime and initial index mtime were both in epoch second `1795883539`. The managed mtime was in `1795883539` and its initial index mtime was in `1795883540`. Stock reported the edit before and after the unrelated add. The managed checkout reported clean before the add and only the staged unrelated file afterward.
- When the unrelated add came first, the two overrides caused stock Git to miss the later edit on both hosts. The Btrfs managed arm matched stock. APFS managed checkouts with blank watched-entry stat fields continued comparing file content and detected every edit.

[Probe script](../index_compatibility.py) · [Btrfs raw observations, Git 2.56.0](index-compatibility-btrfs.json) · [APFS raw observations, Apple Git 2.54.0](index-compatibility-apfs.json)

## Release candidate with blank initial stats

Each config and add order had three natural pairs and one controlled crossing pair per host. For the controlled pairs, a launcher waited before invoking native Git's private `log` inside the managed creation. The clone already existed at that point. Each managed controlled trial verified that the index was published in a later second than the watched file's mtime. Stock creation used its ordinary timing.

| Later Git config | Stock, edit then add | Managed, edit then add | Stock, add then edit | Managed, add then edit |
| --- | ---: | ---: | ---: | ---: |
| Default | 4/4 | 4/4 | 4/4 | 4/4 |
| `core.trustctime=false` | 4/4 | 4/4 | 0/4 | 4/4 |
| `core.checkStat=minimal` | 4/4 | 4/4 | 0/4 | 4/4 |

The counts were identical on APFS and Btrfs. All 24 managed cases on each host started with blank watched-file stat fields. Status detected every watched edit in both add orders, including all six controlled cases per host. The stock misses under the overrides reproduced when an unrelated add advanced an initial index before the watched edit.

[Btrfs release candidate observations](index-compatibility-btrfs-blank.json) · [APFS release candidate observations](index-compatibility-apfs-blank.json)
