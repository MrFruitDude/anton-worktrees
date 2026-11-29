# Native optional-cache qualification

Built the crate from tag `archive-v0.1.0-alpha.2` at `528202497a41587d0fdbbbe3b7d93a30dda97137`. Every timed pair used opposite orders and compared exact success output. Timings are warm and process-level. [Published release](https://github.com/MrFruitDude/anton-worktrees/releases/tag/archive-v0.1.0-alpha.2)

| Linux, 1,480 files and 415 recipes | Wall | CPU | Peak RSS | Process bytes read |
| --- | ---: | ---: | ---: | ---: |
| Downloaded alpha.1 | 7.944 s | 7.824 s | 5,744 KiB | 524,268,748 |
| Alpha.2 default, paired with alpha.1 | 7.993 s | 7.918 s | 5,740 KiB | 524,268,800 |
| Alpha.2 default, paired with cache | 7.985 s | 7.924 s | 5,750 KiB | 524,268,800 |
| Alpha.2 with `--cache` | 6.108 s | 6.046 s | 30,418 KiB | 219,400,030 |

Both default binaries made 254,906 read calls. The cache made 125,839. All Linux timed runs reported zero device read bytes. Values are medians of two runs in each arm.

On a physical Apple Silicon Mac mini, alpha.2 default and cache modes verified the generated V3 (194 files, 97 recipes) and V5 (196 files, 98 recipes) fixtures and rejected shared-block corruption. V3 median wall time was 0.603 s default and 0.594 s cached within their pair group. V5 was 0.628 s default and 0.598 s cached. Alpha.1 took 0.604 s on V3 and 0.629 s on V5. Only generated fixtures and crate source were transferred to the Mac.

The downloaded arm64 alpha.2 package passed its published SHA-256 check on Linux and on the Mac. On the Mac, it returned identical checks with both modes on both archive versions and extracted a verified 2 MiB file with mode `0600`. A second extraction refused to replace it.

[Linux timings](candidate-linux.json) · [Mac timings](candidate-macos.json) · [Downloaded arm64 readback](candidate-published-macos.json) · [Downloaded Linux x86-64 readback](published-linux.json)

To reproduce, generate the Mac fixtures using [candidate-fixtures.py](candidate-fixtures.py) with Zstd 1.5.7. Build the tagged crate with `cargo build --release --locked`. Compile [candidate-linux-time.c](candidate-linux-time.c) with `cc -O2` for Linux process metrics. [candidate-qualify.py](candidate-qualify.py) takes the old and tagged binaries and either the pinned Cargo archive on Linux or the generated fixture manifest on macOS.
