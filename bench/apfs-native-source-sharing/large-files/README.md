# Sharing larger files in T3's APFS checkout cache

This experimental build checks the size of the file that Git created in T3's private staging directory. It considers files of at least 64 KiB for source sharing, then runs the existing byte, ownership and metadata checks on both files. Applications open ordinary files. The published alpha.3 package uses the original threshold.

## Two paired trials

We ran the same packaged T3 nightly `.5413` and Homebrew Git as the earlier native-cache test. Each arm started with a fresh APFS image on the same MacBook, then created one cold worktree and three repeat worktrees. Each repeat shared all 6,001 tracked files with its cache. Capacity was measured after remount, above the initialized source-and-profile baseline. Decimal MB.

| Measure | Control first, native / 64 KiB | Sharing first, native / 64 KiB |
| --- | ---: | ---: |
| APFS volume growth, MB | 273.01 / 211.67 | 272.99 / 211.34 |
| Private cache payload, MB | 127.67 / 65.97 | 127.67 / 65.97 |
| Source files shared with cache | 0 / 230 | 0 / 230 |
| Time in helper after Git, ms | 7 / 578 | 7 / 580 |
| Cache observed ready after cold RPC, ms | 1,193 / 968 | 933 / 1,008 |
| Median repeat checkout RPC, ms | 865 / 775 | 797 / 818 |

Checking only the 230 larger files saved 61.34 and 61.65 MB, about 22.5% in each pair. All 3,343 eligible files in the earlier full-helper trials saved 116 to 117 MB. That earlier helper took 4.40 and 6.99 s after Git returned. The two series ran at different times. Cache readiness and repeat creation reversed direction with trial order in the 64 KiB series. [Full-helper measurements](../README.md) · [Control first](forward.json) · [Sharing first](reverse.json)

## Compatibility

Both arms passed the byte, mode, branch, index, clean-status and normal-edit checks. The edit on a verified source-shared file stayed isolated in each candidate arm. One additional candidate worktree reported clean after changing the bytes of a 6,018-byte file and restoring its original nanosecond mtime. All four ordinary Git controls, both native T3 cache probes and the other candidate probe detected this edit. The affected file was below the threshold. This trial establishes a mismatch with native Git but does not establish its cause. The result rules out enabling this prototype by default. A subsequent trial reproduced the mismatch with the unmodified T3 cache and no Anton on its Git path. [Follow-up against the released adapter and native Git](../edit-detection/README.md)

## Reproduce

Prepare the same fixture, T3 binary and probe build as the [parent study](../README.md). After copying the tagged helper to the new probe build, apply the one-file patch before compiling. Run the parent harness in both trial orders, using fresh scratch space and distinct output files.

```sh
git -C "$anton" show v0.3.0-alpha.3:src/seed/apfs_donor.rs > "$probe_build/src/apfs_donor.rs"
patch "$probe_build/src/apfs_donor.rs" < bench/apfs-native-source-sharing/large-files/donor.patch
cargo build --locked --release --manifest-path "$probe_build/Cargo.toml"
```

These packaged trials used the parent runner at `7774174` and the original fixture bundle. The generated receipts include tool digests, cross-checks, edit outcomes and scratch cleanup. [Size prefilter patch](donor.patch)

## CPU and disk traffic during staging

![Private cache size, CPU and virtual-device traffic for each staging method](staging.png)

Six additional trials timed the Git command that populates the private cache tree. Each used a new ownership-enabled APFS image and the same 6,001-file source. They ran in Git, full, 64 KiB order, then reversed. Both helper binaries matched the SHA-256 values from the corresponding packaged T3 experiments. All six staging trees passed file and mode checks. Every disk passed an uncached 1 MiB read/write counter control.

| Two-trial mean | Native Git staging | Full sharing | 64 KiB minimum |
| --- | ---: | ---: | ---: |
| CPU, command and children | 0.52 s | 3.22 s | 0.71 s |
| Command wall time | 0.65 s | 4.51 s | 1.26 s |
| Virtual-device reads | 0 MB | 233.56 MB | 123.40 MB |
| Virtual-device writes | 131.65 MB | 138.66 MB | 133.46 MB |
| Read operations | 0 | 8,900 | 1,984 |
| Write operations | 6,293 | 6,977 | 6,518 |
| Private cache payload | 127.67 MB | 10.89 MB | 65.97 MB |

The large-file policy used 78% less CPU and read 47% fewer bytes than full sharing during this stage. Native Git had the lowest CPU and total traffic. The source and Git objects were warm after setup. The counters include filesystem metadata and the final per-volume flush. Command wall time and CPU exclude the flush, fixture setup, verification, T3 RPC and browser UI. These counters measure the virtual block device and cannot establish physical SSD wear. [Six raw records and counter checks](io.json)

To repeat, compile the full and patched helpers separately, then use a fresh disposable scratch directory on macOS.

```sh
PYTHONPATH=bench /opt/homebrew/bin/python3 -B bench/apfs-native-source-sharing/large-files/measure.py \
  --runner bench/apfs-native-source-sharing/run.py --fixture "$fixture_clone" \
  --full "$full_binary" --large "$large_binary" --scratch "$scratch" --output "$results"
```

[Measurement script](measure.py)
