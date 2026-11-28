# Isolated virtual block I/O

Medians of four paired trials per filesystem. Each arm created four 16 MiB worktrees and ran clean status, a checksum read, two private file edits, and dirty status. Totals include source preparation, Anton registration, warmup, maintenance, and Btrfs seed cleanup where applicable.

| Filesystem | Arm | Read MiB | Read ops | Written MiB | Write ops | Create written MiB |
|---|---|---:|---:|---:|---:|---:|
| APFS | Git | 0.00 | 0 | 99.96 | 1,131 | 64.71 |
| APFS | Anton | 64.00 | 1,856 | 52.73 | 816.5 | 0.98 |
| Btrfs | Git | 0.00 | 0 | 108.43 | 960.5 | 68.12 |
| Btrfs | Anton | 64.00 | 512 | 64.13 | 1,248 | 3.47 |

- **APFS.** Anton wrote 47.2% fewer bytes and completed 27.8% fewer writes. Read plus written bytes rose 16.8%. The median clean-status windows accounted for 56.00 MiB of Anton reads.
- **Btrfs.** Anton wrote 40.8% fewer bytes and completed 29.9% more writes. Read plus written bytes rose 18.2%. The median clean-status windows accounted for 64.00 MiB of Anton reads.

All 16 Anton checkouts per filesystem reported a seed hit. Every checkout checksum matched Git in its pair. Each APFS Anton checkout added less than half a payload in allocation. Btrfs FIEMAP found exact 16 MiB seed-to-target extent overlap on every Anton checkout. Dirty status found exactly the two edited paths and their source files retained their original sizes.

Each arm used a fresh private image. APFS counters came from the I/O Registry block driver matched to that image's whole BSD disk. Linux used the dedicated Btrfs `vdb` in a networkless QEMU/KVM guest and read `/sys/block/vdb/stat`. A 1 MiB write and uncached read validated each counter before measuring. The harness flushed only the fixture volume between phases. The fixture used its natural cache state, so stock Git served these workload reads from cache. The counters include virtual-device filesystem metadata traffic. They measure neither host SSD writes nor wear.

Both binaries came from source commit `c2bef6be6a97273b92fe79880f5ea88c4002421d`. Source archive SHA-256 `0aefd603128a0af7aa0c994ccca14f3fb2572284165f73a2276a13fd6cea1544`. Raw runs contain the per-platform binary hashes and control deltas.

[APFS raw runs](device-io-apfs.json) · [Btrfs raw runs](device-io-btrfs.json)
