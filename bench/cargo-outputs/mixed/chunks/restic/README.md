# Restic comparison on the mixed Cargo corpus

Restic 0.20.0 backed up all 1,480 artifacts from 12 Anton worktrees. The exact input totaled 2,661,710,220 logical bytes. The runner copied it into numbered anonymous directories, verified the staged hashes, and used a fresh encrypted repository for each compression mode. Each run used the local backend on ext4, repository format 2 and `--no-cache`, in a Linux network namespace with only loopback and no routes. The workload included only these artifacts and their containing directories.

| Mode | Complete repository file bytes | Allocated ext4 bytes | Backup wall / CPU | Backup peak RSS | Restore wall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Auto, the default | 204,668,667 | 205,778,944 | 23.11 s / 20.83 s | 229,504 KiB | 74.07 s |
| Max | 196,045,055 | 197,165,056 | 28.24 s / 48.28 s | 527,432 KiB | 73.40 s |

Max used 4.19% fewer allocated bytes than auto. Relative to logical input, the complete allocated repositories were 12.93× and 13.50× smaller. File totals include data packs, index, encryption keys, snapshot and configuration. Allocated totals also include directory blocks. Both repositories passed `restic check --read-data`, and independent SHA-256 verification matched all 1,480 restored paths and 2,661,710,220 bytes. The uncompressed restore directory and scratch repository were removed after verification. This is one run per mode. Each staged file received `fsync` and advisory cache eviction before backup. Timings exclude staging, repo initialization, full integrity checking and independent post-restore hashing. These are archive footprints and restore times.

The Linux amd64 binary came from the official release. The compressed asset was verified with the release's `SHA256SUMS` entry `0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7`; the unpacked executable SHA-256 was `c109579d3a1a4d26094bef5400ac5645fceb1043414c05f51b8fb48272001c72`. [Official restic 0.20.0 release](https://github.com/restic/restic/releases/tag/v0.20.0)

Generate a local [input manifest](../../inventory.py) and stage the executable whose digest is given above. Use an ext4 scratch directory large enough for the source tree, archive and restored files. The local runner verifies the restic executable and checks the network namespace.

```sh
unshare -Urn -- python3 compare.py --restic "$RESTIC" --inventory "$INVENTORY" \
  --scratch "$SCRATCH" --output "$SCRATCH/restic-result.json"
```

[Raw measurements and repository accounting](result.json) · [Runner](compare.py)
