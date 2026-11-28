# Native compression in T3's Mac checkout cache

See the [latest corrected checkout and browser results](current/README.md) for T3 `.5399`.

On all 1,615 TypeScript files in the pinned public T3 server source, streaming the private cache directly into APFS compressed files reduced retained space **15.5%**, device read bytes **37.0%**, and device write bytes **22.4%**. Cache preparation took longer and used more CPU. This implementation is an experiment for specific verified fixtures.

![Storage and device I/O for four T3 worktrees](t3-storage-io.png)

Each result covers two reversed trial orders on one Apple Silicon Mac. Each arm started a real packaged T3 nightly on a fresh image, performed one cold checkout followed by three verified hits over a persistent RPC connection, and ran external Git status and checksum checks. All figures below use decimal MB.

| Four checkouts | Built-in T3 cache | Streamed compressed cache |
|---|---:|---:|
| Retained volume, including source, Git and cache | 124.46 / 124.49 MB | 105.21 / 105.21 MB |
| Virtual device read | 157.72 / 157.68 MB | 99.34 / 99.34 MB |
| Virtual device written | 85.82 / 85.12 MB | 66.30 / 66.43 MB |
| Read operations | 7,750 / 7,752 | 8,199 / 8,221 |
| Write operations | 4,176 / 4,134 | 4,049 / 4,063 |
| Private cache materialization CPU, including subprocesses | 0.40 / 0.38 s | 1.06 / 1.13 s |
| First response to observed cache availability | 360 / 361 ms | 925 / 1,062 ms |

The processor time covers the cache builder and its children through the harness's mode checks. The device counters include file verification, filesystem metadata and four worktrees. They exclude fixture setup, the separate server user-data directory and physical SSD controller behavior. Each counter run calibrated a known disk write. Capacity was read across image remounts. Starting with just the source and its Git repository already occupied 46.12 MB above empty. Even an additional checkout cache and four checkouts that cost zero bytes could only reduce the 124.48 MB total by 2.70× at this accounting boundary.

The streamed builder left 403 of 1,615 source files transparently compressed. All contents, executable modes and a relative symlink matched. A separate incompressible 1 MiB file served as a clone-ID control. Every first checkout had an independent copy, and every cache hit shared the expected clone ID. Native cache guards, index writing, and publication ran inside the original T3 binary. This study measured checkout RPCs and external status. Browser navigation has its own [paired holdout](../results/thread-open-holdout.md). [Full-source raw observations](t3-stream-all.json)

## Where the savings came from

On the 256 largest server TypeScript files, all 256 compressed. The same streamed implementation reduced whole-volume use from 81.24 to 64.10 MB. Device reads fell from 105.75 to 53.85 MB, and writes from 51.56 to 34.68 MB. Cache-ready delay increased in both pairs. A two-step version first let Git write the plain cache, then compressed a private copy before T3 published it. It saved similar space but wrote about 60 MB. First-hit latency changed direction between measurement series. [Direct stream](t3-stream.json) · [Two-step timing](t3-final.json) · [I/O](t3-io.json) · [Repeat](t3-repeat-io.json)

A separate Rust seed experiment on the same 256-file fixture created four worktrees using stock Git, Anton with a plain seed, and Anton with a compressed seed. Across both initial pairs, remounted volume use was 130.87, 56.30, and 39.20 MB, respectively. Median create plus first status was 136, 209, and 223 ms. A first full read after remount took 69, 67, and 76 ms. Four subsequent reads per image had median times of 19, 18, and 21 ms. Host caching can survive an image remount. All sixteen managed creations hit their seed and an in-place write stayed local. [CLI raw observations](runs.json) · [Repeat](cli-repeat.json)

## Reproduce

Use a Mac with APFS, `diskutil image attach`, Python 3, Rust, Node and Homebrew Git. Use an existing full public T3 source clone containing commit `c48413adf9ccba9aace252012155bdc8e99b9e5a`. The fixture builder checks each Git blob against its published SHA-256 manifest offline. The runners use private images and local disposable server profiles. They do not change any installed service.

From the Anton repository root:

```sh
proof=$(pwd)/bench/apfs-compression
out=$(mktemp -d)
manifest=bench/results/t3-source-corpus-linux-btrfs.json.gz
python3 "$proof/fixture.py" --repo "$T3_SOURCE" --manifest "$manifest" --output "$out/large.tar.gz"
python3 "$proof/fixture.py" --all-typescript --repo "$T3_SOURCE" --manifest "$manifest" --output "$out/all.tar.gz"
python3 "$proof/t3_compression.py" --t3 "$T3_BINARY" --fixture "$out/all.tar.gz" --stream --measure-io --output "$out/full.json"
python3 "$proof/t3_compression.py" --t3 "$T3_BINARY" --fixture "$out/large.tar.gz" --measure-io --output "$out/copy.json"
git archive 6fec1b3 Cargo.toml Cargo.lock src | tar -x -C "$out"
(cd "$out" && git apply "$proof/compression.patch" && cargo build --release --locked)
python3 "$proof/measure.py" --binary "$out/target/release/strata-worktrees" --fixture "$out/large.tar.gz" --output "$out/cli.json"
```

The direct-stream experiment accepts exactly two known Git trees. Archiving and checking out an arbitrary tree can produce different bytes or modes due to Git attributes, filters, export options and local configuration. Extending that path to other repositories requires parity checks before eligibility. The released Anton package uses ordinary copy-on-write files.
