# Direct byte verification of transparent APFS files

The experimental Rust cache writer inflates a selected Git blob, verifies its Git object ID, writes its packed bytes into a native compressed APFS file, then reads that file through the kernel. Keeping the verified plaintext for one file allows an exact byte comparison on readback. The previous writer instead hashed the plaintext and the readback separately using SHA-256. The candidate reuses two buffers and inflates directly behind the Git object header. Both writers verify the full pack, the compressed entry CRC, exact zlib stream consumption, object length and Git identity.

| Median of six native Mac mini stages | Wall time | Process CPU | Selected encoding phase |
| --- | ---: | ---: | ---: |
| Native Git checkout-index | 194.46 ms | 178.46 ms | n/a |
| Selective Rust, digest comparison | 181.37 ms | 263.81 ms | 95.86 ms |
| Selective Rust, byte comparison | 180.74 ms | 253.94 ms | 86.84 ms |

Direct comparison reduced median CPU by 3.7% against the previous selective writer. Its median remained 42% above native Git. These are private materialization stages with a prepared repository on a warm host volume. Timings exclude T3 RPC, installation and application startup. [All samples and binary hashes](stage-times.json)

Each of 18 stages produced the same 1,617-entry path, mode and content manifest, including 1,615 public TypeScript files, a relative symlink and an incompressible control. Both experimental arms left exactly 320 files transparently compressed. The regenerated pack selected one more file than the earlier MacBook study. Every arm used the same packed repository and tree on this Mac mini. A preflight that required the previous pack's exact selection count stopped before timing all arms. Both measured builders also passed their waiting-and-cleanup Rust test. [Earlier packaged T3 comparison](../README.md)

## Reproduction

On arm64 macOS with Homebrew Git and Python, use the [public fixture builder](../../../README.md) and place the resulting archive at `fixture.tar.gz` in a fresh private directory. Prepare one `control/materialize.rs` and its matching `resource_fork.rs` by applying the [selective writer patch](../materialize.patch) to the [original Rust stage](../../t3/materialize.rs). Copy the directory to `candidate`, and apply the [readback change](materialize.patch) to its materializer. Build each with `rustc --edition 2021 -O -D warnings materialize.rs -o writer` inside its own directory. Run the [timing script](measure.py) from the fresh directory. The measured materializer source SHA-256 hashes were `e20a24b82235bf5636a3876bc6b67b14a8ce8ddc0ed86248b4b1c5ee9e1590fe` and `45567dd5dd88bd817331d82d01ca8ae4e5a20e5019af0c54768bd0756d0af3dd`, respectively.
