# Reading existing Anton archives without libzstd

`ruzstd 0.9.1` read the complete existing V5 Cargo archive without changing the archive format. The proof checked all **415 decoded recipe SHA-256 values** and matched the **1,480 path names, sizes and hashes** against the pinned inventory. The proof contains no libzstd dependency. It also matched released `anton-archive` extraction on a V3 archive made with an independently trained dictionary and the repository's synthetic V5 two-hop fixture.

The archive has a global Zstandard dictionary and may point each compressed block to an earlier decoded block. Ruzstd parses the formatted trained dictionary with its public `Dictionary` API. For a raw donor, the adapter supplies the donor bytes, default entropy state and initial offsets `[1, 4, 8]`, then explicitly selects it after reading the frame header. The same logic handles a donor that itself has a donor. A second codec, `zstandard 0.1.9`, matched the three sampled extractions using its documented direct dictionary API. It requires Rust 1.96 and was exercised only on those samples. [Ruzstd](https://github.com/KillingSpark/zstd-rs) · [Ruzstd FrameDecoder source](https://docs.rs/ruzstd/latest/src/ruzstd/decoding/frame_decoder.rs.html) · [Zstandard dictionary options](https://docs.rs/zstandard/0.1.9/zstandard/#dictionaries) · [RFC 8878 dictionaries](https://www.rfc-editor.org/rfc/rfc8878.html#section-5)

The released archive CLI still uses C libzstd for both writing and reading. A reader migration can keep the existing V3/V5 bytes. Adoption still requires malformed-input and resource-limit qualification, including exact decoded-size limits during decode, and a representative latency study. The probe uses trusted fixtures. The full corpus ran on Linux. The primary reader also decoded the public two-hop fixture on a physical Apple Silicon Mac mini running macOS 27.0.1.

## One Linux timing pair

| Warm, single core | Wall | CPU |
|---|---:|---:|
| Released alpha.2 default check, libzstd | 7.80 s | 7.77 s |
| Ruzstd proof with inventory comparison | 16.10 s | 15.89 s |

The proof loaded the whole archive into memory and compared against an external inventory. The released checker used positional reads and its archive index. The results describe these two implementations on this host. Memory use was not measured. [Raw results](result.json)

## Reproduce

From the repository root, use Rust 1.96 or later with the included lockfile. The first command checks the public fixture with both libraries. An optional zero-based entry number selects a different file. The second command checks every file against an independently recorded inventory using Ruzstd.

```sh
manifest=bench/cargo-outputs/mixed/chunks/rust-codec/Cargo.toml
cargo run --release --locked --manifest-path "$manifest" -- crates/anton-archive/tests/data/depth-two.anton
cargo run --release --locked --manifest-path "$manifest" -- PINNED_V5 --all PINNED_INVENTORY
anton-archive check PINNED_V5
```

The V3 sample used the older C-backed packer with `pack INVENTORY OUTPUT fixed 4096 12 4096 false`. The public fixture is [depth-two.anton](../../../../../crates/anton-archive/tests/data/depth-two.anton). The private corpus and inventory are represented by their SHA-256 values in the results. No source file paths or payloads are included.

To run only Ruzstd, add `--no-default-features` before the argument separator. This ran on the Mac mini with Rust 1.93.0 and produced the same fixture digest as both Linux decoders.
