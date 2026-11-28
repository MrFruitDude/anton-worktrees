# Checkout time across file sizes on Btrfs

On 32 packed, incompressible 4 MiB files, the published RC1 created a prepared worktree in 32.2 ms versus 316.9 ms with stock Git. The following clean status took 1,790 ms versus 435 ms. Charging both operations reverses the creation-only result. On each smaller workload, stock Git won on creation alone.

| Tracked payload | Stock create | Anton create | Stock first status | Anton first status | Anton seed preparation |
| --- | ---: | ---: | ---: | ---: | ---: |
| 16 binary files, 64 KiB total | 9.6 ms | 21.7 ms | 2.4 ms | 23.0 ms | 2.33 s |
| 256 text files, 4 MiB total | 15.9 ms | 28.9 ms | 16.8 ms | 46.2 ms | 1.70 s |
| 128 binary files, 16 MiB total | 16.6 ms | 24.1 ms | 56.1 ms | 107.3 ms | 0.20 s |
| 32 binary files, 128 MiB total | 316.9 ms | 32.2 ms | 435.4 ms | 1,790.4 ms | 8.91 s |

Each workload used six balanced pairs and one preparation. Inputs were deterministic. Git repacked the objects before timing. Each checkout used an existing branch, the lock and checkout-worker arguments used by T3, and a new destination. A trace confirmed every Anton seed hit. Each checkout passed status, SHA-256, executable-mode, and symlink checks. The timings include process startup and use natural OS caching on a shared host. Seed preparation is one observation per fixture. No T3 server ran in this experiment. [Raw timings and CPU](checkout-crossover-linux-rc1.json) · [Runner](../checkout_crossover.py)

In a separate 14-round comparison on 128 loose 128 KiB files, combining the symbolic-branch check with revision lookup and removing one Git subprocess for registered ordinary roots brought median creation from 24.1 to 21.9 ms. Stock Git measured 28.0 ms. The first status measured 100.0 ms with the candidate and 56.0 ms with Git. Workload, packing, and host load differ from the table. [Raw comparison](checkout-dispatch-linux.json) · [Runner](../checkout_probes.py)
