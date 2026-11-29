# Anton Archive preview qualification

The published Linux x86-64 and Apple Silicon archives both passed checksum verification, file creation, round-trip extraction, and refusal to replace an existing output. The Linux executable checked all 1,480 recorded build artifacts against 415 distinct recipes. All names, sizes and hashes matched the original inventory. The Mac executable read a depth-two archive produced by the earlier encoder and recovered the exact 12,288-byte sample. [Published packages](https://github.com/MrFruitDude/anton-worktrees/releases/tag/archive-v0.1.0-alpha.1) · [Four-target CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46304871508) · [Linux](linux-x86_64.json) · [Mac](mac-arm64.txt)

On the 12-directory replay, directory capture produced an 80,487,243-byte archive from 2,661,710,220 logical bytes in 258.5 seconds. It read its test inputs from private copies of the selected outputs. Every inventory entry matched, and GNU ar opened the extracted Rust library. A source build with the pinned inventory and dictionary training reproduced the historical archive byte for byte at 77,833,562 bytes, SHA-256 `07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853`. These figures measure archive length. The mounted worktree comparisons separately account for physical allocation. [Directory capture and verification](../../cargo-outputs/mixed/chunks/archive-cli/result-linux.json) · [Original source and archive record](../../cargo-outputs/mixed/chunks/two-hop/final.json)

## Verification cost

The packaged algorithm checks each distinct recipe once and compares its decoded digest with the expected digest of every file that refers to it. Across four paired warm Linux runs on the pinned archive, median wall time fell from 19.63 to 7.97 seconds and process CPU from 19.45 to 7.93 seconds. Both arms verified all 1,480 file entries. The control decoded each entry separately. Each command ran in a fresh process with the host page cache warm. The comparison covers archive verification only. [Raw trials](verification-cost.json)

To reproduce, check out `bef540955544cc91c89d82b1bf145f1bb776ba16`. Build the release crate and copy its binary. Apply the [control patch](per-entry.patch) to another checkout, build with the same release settings, then run the comparison with the pinned archive.

```sh
python3 verify.py --archive "$ARCHIVE" --release "$RELEASE_BIN" \
  --control "$CONTROL_BIN" --output verification-new.json
```
