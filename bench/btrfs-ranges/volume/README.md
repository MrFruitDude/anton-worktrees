# Full-volume Btrfs accounting on public T3 source

Thirteen Git checkouts used 1,954 MB with stock Git on plain Btrfs and 419 MB with zstd plus Anton. The combined reduction averaged 4.66×. Starting with an already compressed volume, adding Anton reduced allocation by 53%. Enabling compression also increased checkout CPU and elapsed time.

![Whole-volume space used by the four configurations](storage.png)

| Filesystem and worker | First run | Reversed run |
| --- | ---: | ---: |
| Plain Btrfs, Git | 1,954 MB | 1,953 MB |
| Plain Btrfs, Git + Anton | 577 MB | 576 MB |
| Btrfs zstd, Git | 889 MB | 888 MB |
| Btrfs zstd, Git + Anton | 421 MB | 418 MB |

Each trial booted a networkless guest with its own new Btrfs device. Git first created the main checkout and twelve sparse worktrees from the same [pinned public commits](../../results/t3-source-corpus.md). The [buffered range worker](../buffered/README.md) then ran to completion in 75 passes. All four trials verified 78,259 tracked files against Git, checked status and tested an independent edit.

After each phase the guest synchronized, unmounted and remounted the fixture. The table sums Btrfs allocation counters for data, metadata and system blocks, subtracting the corresponding empty filesystem. It includes the Git object catalog, per-file metadata, checkout indexes and worker database. Decimal MB are rounded to the nearest million bytes. Earlier tracked-file extent measurements answer a narrower question.

| Mean per phase, two runs | Plain | zstd |
| --- | ---: | ---: |
| Native checkout creation, all thirteen | 10.32 s | 17.97 s |
| Native checkout CPU | 11.28 s | 20.79 s |
| Native checkout device writes | 1,797 MB | 733 MB |
| Anton maintenance through final flush | 42.64 s | 30.06 s |
| Maintenance device reads | 1,745 MB | 677 MB |
| Maintenance device writes | 356 MB | 319 MB |

In the zstd plus Anton arm, filesystem metadata occupied about 158 MB above the empty volume. The Git catalog's data blocks added another 157 MB. Together these two observed components already exceeded the 195 MB budget for a whole-volume 10× reduction on this fixture. Further sharing of ordinary file data alone cannot close that gap with those components fixed.

The zstd arm used filesystem-wide compression at level 3 from the first write, including the catalog and database. Real device counters come from the guest's dedicated virtual disk. The guest cleared its page cache before maintenance. The checkout phase includes Git registration and sparse configuration. The experiment used two virtual CPUs and measured no browser actions. It provides no estimate of physical SSD wear or of changing the mount options on an existing installation.

Run the host script with paths to the experimental worker, the public bare Git catalog, the kernel, QEMU executable, BIOS directory and output JSON. The two arms alternate in reversed order. No host mount changes are required. [Host runner](volume.py) · [Guest measurement](guest_volume.py) · [Raw device counters](results.json) · [Chart script](chart.py)

Eight more plain-volume trials compared four worker indexes. Storing repeated paths once reduced the worker database from 27.77 to 15.54 MB and maintenance writes by 23.5% on average. [Whole-volume queue comparison](queues/README.md)
