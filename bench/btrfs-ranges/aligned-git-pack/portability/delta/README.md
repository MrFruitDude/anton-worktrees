# Delta-base packs through native Mac Git maintenance

Git 2.52.0 on an Apple Silicon Mac mini accepted the Linux-generated `--delta-base` pack with `index-pack --strict`. Both reachable blobs used REF_DELTA entries backed by synthetic blobs. Default `git fsck` reported both synthetic blobs as dangling and exited successfully. The two real asset IDs, their full bytes, both commits, native worktree status and edit isolation all passed before and after each maintenance command. [Raw results](results.json)

Each command ran once in a fresh APFS repository with two independent 1 MiB assets and ten reachable objects. The installed pack mtimes were one hour old, within default GC's retention period and older than the immediate-prune cutoff.

| Command | Helper objects afterward | Reachable assets afterward | Original pack retained | Aligned payload pages in surviving packs | Total logical pack bytes |
| --- | --- | --- | --- | ---: | ---: |
| Before maintenance | 2, both reported dangling | REF_DELTA | Yes | 512 | 2,245,745 |
| `git gc` | 2 in a cruft pack, both reported dangling | Ordinary blobs | No | 256 | 4,343,441 |
| `git repack -ad` | 0 | Ordinary blobs | No | 0 | 2,098,780 |
| `git repack -ad -F` | 0 | Ordinary blobs | No | 0 | 2,098,780 |
| `git gc --prune=now` | 0 | Ordinary blobs | No | 0 | 2,098,780 |

Default GC retained both helpers and duplicated the reachable payload into a separate ordinary pack. The three helper-removing commands emitted the same ordinary Git pack byte for byte. The reachable object set remained identical in every arm.

All four commands invalidated storage hints tied to the original pack identity. In the default GC arm, 1 MiB of payload happened to match the original aligned offsets in replacement pack data. The probe verified those bytes by inspecting the new packs. This measures logical alignment and pack identity on APFS.

## Reproduce

Build the [writer](../../src/main.rs) with `cargo build --locked --release`. Generate the fixture with the Linux producer and transfer only `delta.pack` and `manifest.json` to private APFS scratch. The Mac runner regenerates the same fixture and uses the [portability helper](../run.py) to build the normal metadata pack.

```sh
python3 run.py prepare --producer "$PRODUCER" --output "$ARTIFACTS"
python3 run.py verify --artifacts "$ARTIFACTS" --scratch "$SCRATCH" \
  --git /opt/homebrew/bin/git --output "$SCRATCH/results.json"
```
