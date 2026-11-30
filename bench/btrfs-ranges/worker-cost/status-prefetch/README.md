# Reading ahead during the first Git status

Across two reversed blocks on compressed Btrfs, four concurrent readers roughly halved the time from checkout to clean status for Anton RC7. Stock Git beat the prototype in one of the two blocks. All three routes returned ordinary, independently writable worktrees. [Raw trials](results.json)

![Paired times for native Git and packaged T3, with retained allocation](comparison.png)

| Route | Median checkout, blocks 1 / 2 | Median checkout + first status, blocks 1 / 2 | CPU across 12 creates and statuses, blocks 1 / 2 | Retained after 12, blocks 1 / 2 |
| --- | ---: | ---: | ---: | ---: |
| Stock Git | 1.30 / 1.06 s | 1.69 / 1.29 s | 13.57 / 12.91 s | 749.51 / 750.01 MB |
| Anton RC7 | 0.22 / 0.23 s | 2.32 / 2.56 s | 15.86 / 19.23 s | 290.75 / 290.98 MB |
| RC7 with concurrent reads | 0.22 / 0.25 s | 1.23 / 1.34 s | 19.00 / 17.51 s | 292.03 / 291.25 MB |

The helper starts native Git status, gets tracked paths with `git ls-files -z` and reads ahead with four threads until status finishes. Both commands, all worker CPU, and the final joins are charged to the timed operation. In these trials the workers reached every file, reading 114.35 MB of logical data per tree and 1.37 GB across twelve trees. This increased checkout-phase device reads by just 49,152 bytes per block versus RC7. Read operations rose from 40,237 to 41,052 and from 40,296 to 41,016. Stock recorded zero checkout-phase device reads. The guest's two vCPUs, storage and natural cache state affect that tradeoff. [Rust helper](prefetch.rs)

A second experiment issued kernel hints instead of reading file bytes into the helper. It removed those userspace copies and reduced device read operations about 1.75% in both blocks. Its latency advantage changed direction. [Kernel hint comparison](advice/README.md)

Whole-device writes from empty through twelve trees fell from 305.38 / 305.13 MB with RC7 to 302.90 / 302.35 MB with the prototype. Stock used 756.79 / 756.80 MB. Retained space includes source, original Git pack, cache, installed release and filesystem metadata on the test device. Device counters include guest filesystem metadata. Physical SSD traffic and wear were unmeasured.

The first block used stock, RC7 and parallel reads. The second reversed order. Each arm used a new isolated VM and device, with the same pinned 6,001-path public T3 bundle. The release hit all 48 managed checkouts. Every tree passed tracked object ID, mode and clean-status checks. In each guest a cross-worktree hard link and rename succeeded, and one edited tree passed isolation and restore. Strict fsck and the unchanged original pack were verified in all six guests. Measurements used `GIT_OPTIONAL_LOCKS=0`. Normal timing variation was visible even between stock runs on the shared host.

Build the helper with `rustc --edition=2021 -O prefetch.rs -o prefetch` in this directory. Pass it as `--binary` to the runner, along with the pinned RC7 release, bundle, inventory and private KVM paths. The helper uses Linux x86-64 openat2 and a fixed fixture. It is a research executable. [Runner](run.py) · [Isolated-device setup](../../aligned-git-pack/fs-compression/snapshots/README.md)
