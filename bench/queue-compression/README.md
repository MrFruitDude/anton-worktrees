# Transparent compression of the worker database

Twelve isolated Btrfs guest runs used a read-only backup of the 78,259-row public-source queue. Each mount and property combination ran twice in reversed order. On a plain volume, explicitly requesting zstd on the new SQLite file reduced the remounted footprint after rebuild from 50.03 to 6.59 MiB. On a volume mounted with zstd, the default and explicit settings both used about 6.6 MiB. With a parent directory carrying the no-compression flag, the explicit property restored compression on the new file.

| Plain volume, means of two runs | Default | zstd on database |
| --- | ---: | ---: |
| Virtual-device bytes written | 198.05 MiB | 107.81 MiB |
| Virtual-device bytes read | 160.65 MiB | 121.43 MiB |
| Write operations | 9,713 | 10,594 |
| Guest CPU | 1.20 s | 1.89 s |
| Flushed workload time | 1.59 s | 1.97 s |

The workload includes materialization, idle checks, cold and warm queries, random updates, interrupted writes, recovery, reindex and rebuild. Both settings passed logical validation. Enabling compression on every cache would spend extra compute on this fixture. The released worker uses the filesystem default. Measurements are from virtual disks and do not measure SSD wear. [Raw checks and phase counters](results.json) · [KVM runner](run.py)
