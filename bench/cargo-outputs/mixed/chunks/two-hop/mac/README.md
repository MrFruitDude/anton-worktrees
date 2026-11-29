# Native Mac and Linux two-hop compatibility smoke

Apple Silicon macOS 27.0.1 and x86-64 Linux built the same finalized source and lockfile. The Linux compiler was rustc 1.99.1. The Mac compiler was rustc 1.93.0. The Mac used a disposable Cargo dependency cache after the offline build found a missing Zstandard crate.

| Format | Fixture | Max donor depth | Depth-two blocks | Archive bytes |
| --- | --- | ---: | ---: | ---: |
| ANTLAB05 | Six distinct real Cargo artifacts plus one synthetic witness | 2 | 18 | 178,918 |
| ANTLAB03 | One synthetic one-hop control | 1 | 0 | 6,480 |

Both builds produced byte-identical archives. The V5 SHA-256 was `a69ad499c4f01a7bd3062c5c5e1f6fbb0fe59d1202588293893996f049d4be60`. The V3 SHA-256 was `890c8454a592e137dd2b710e3503d8797103716e25497f691babc4e3610a0a0a`. The V5 fixture had 447,750 logical bytes. Every real input was checked against the mixed public inventory before copying. The synthetic V5 recipe had one independent, one first-hop and one second-hop block.

Both native binaries verified every file and checked 1,024 sampled ranges per archive. Independent CLI reads matched each whole file and both synthetic V5 chunk boundaries. A CLI read crossing the V3 boundary also passed. The same checks passed after transferring each archive to the other platform. A second pack targeting the original output was rejected on both platforms and preserved the archive digest. The test used fixed 4 KiB anchors, Zstandard level 12, no trained dictionary and delta encoding enabled.

For a local rerun, use [prepare.sh](../prepare.sh) to prepare the crate, and build it with `cargo build --release --locked`. Run the following in that new crate directory. `LAB` points to this directory of test scripts. The fixture generator expects the original mixed inventory or a compatible replacement. You can transfer the generated `native/` and `compat-*.json` files to the Mac separately. Each host must run its own native build.

```sh
python3 "$LAB/stage.py" --inventory "$MANIFEST" --output "$PWD"
python3 "$LAB/check.py" --binary target/release/anton-chunk-study --output local.json
```

[Mac results](mac.json) · [Linux results](linux.json) · [Mac reading Linux archives](mac-foreign.json) · [Linux reading Mac archives](linux-foreign.json)
