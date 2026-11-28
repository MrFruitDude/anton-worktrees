# Official T3 Linux checkout qualification

The official Linux x86-64 build of T3 `v0.1.14-nightly.20261128.5399` targets `c48413adf9ccba9aace252012155bdc8e99b9e5a`. The downloaded archive matched both the release's SHA256SUMS and its GitHub asset digest. The extracted executable reported the pinned version. [Official release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261128.5399) · [Artifact evidence](artifact-verification.json)

## Native checkout path

Both disposable Btrfs profiles omitted the `fastWorktreeCheckout` capability. The setting defaulted to false, accepted true, persisted after server restart, then accepted and read back false. Each profile made four checkout RPCs. Three used the same source revision under distinct new branches, and one used a divergent revision. Git Trace2 recorded one native `git worktree add` per request. All eight checkouts passed branch, commit, tracked path, mode, content and clean status checks. The checkout cache directory was absent at all ten samples. The cloner for this T3 revision requires Darwin. [Pinned cloner source](https://github.com/pingdotgg/t3code/blob/c48413adf9ccba9aace252012155bdc8e99b9e5a/apps/server/src/vcs/CheckoutCloner.ts#L29-L34) · [Observations](qualification-pinned.json)

## Background sharing and thread opens

The synthetic repository contained 64 generated 32 KiB regular files and a tracked symlink. The stock profile's matching sample extents stayed independent. The preview profile used the same native checkout route with a locally optimized Anton release build from `a3d59080e504cd199a517067a4365d8399906b05`. Its registered background maintenance reached idle after four calls. The kernel accepted 8,355,840 logical bytes. The matching sample became physically shared, the divergent sample stayed distinct, and manifests and Git status still matched. Accepted bytes describe comparison and sharing work. Whole-volume allocation was outside the measurement.

Each profile recorded **eight thread opens** in Chromium. Four were first visits to distinct synthetic threads, followed by one revisit to each. All 16 opens across the two profiles matched their route and visible transcript marker. The harness inserted 12 synthetic messages per thread and issued zero provider turns. The checkout RPCs are counted separately. Browser and RPC times are diagnostic observations from one profile per arm. [Sanitized observations](qualification-pinned.json)

## Reproduce

Use Linux x86-64, Python 3.11 or newer, Git, Node with built-in Fetch and WebSocket, a matching Chromium and ChromeDriver pair, and a private scratch directory on Btrfs. The recorded harness expects `git`, `node`, `chromedriver` and `chromium` under `/usr/bin`, plus `findmnt` on PATH. Build the preview from its pinned source with Cargo and a C compiler for bundled SQLite. Run the following from this results directory. Replace the example scratch path with an empty private directory on Btrfs.

```sh
set -eu
results_dir=$(pwd -P)
scratch=/absolute/path/on/btrfs/empty-directory
mkdir -p "$scratch"
scratch=$(cd "$scratch" && pwd -P)
test "$(findmnt -n -o FSTYPE -T "$scratch")" = btrfs

archive=t3-0.1.14-nightly.20261128.5399-linux-x64.tar.gz
base=https://github.com/pingdotgg/t3code/releases/download/v0.1.14-nightly.20261128.5399
(
  cd "$scratch"
  curl -fLS "$base/$archive" -o "$archive"
  sha256sum -c "$results_dir/archive.sha256"
  tar -xzf "$archive"
)

git clone --depth 1 --branch v0.3.0-alpha.1 \
  https://github.com/MrFruitDude/anton-worktrees.git "$scratch/anton"
test "$(git -C "$scratch/anton" rev-parse HEAD)" = a3d59080e504cd199a517067a4365d8399906b05
cargo build --manifest-path "$scratch/anton/Cargo.toml" --release --locked

python3 -B "$results_dir/harness/qualify.py" \
  --t3 "$scratch/${archive%.tar.gz}/t3" \
  --preview "$scratch/anton/target/release/strata-worktrees" \
  --scratch "$scratch" --output "$scratch/reproduction.json"
```

The measured preview used Rust 1.99.1. Compare the reproduced fixture manifests against the recorded values below. An independently built executable can have a different hash. [Runner](harness/qualify.py) · [Regenerated fixture evidence](fixture-verification.json)

| Fixture revision | Tracked manifest SHA-256 |
| --- | --- |
| Main | `35540f41e64d6c86dd847c576129e7e17275622f5252ea6107f4abd35df33bae` |
| Divergent | `ee98ca74130bd1919e3df4a6030d3aa7629694525e819f21bc6a73a282995f6f` |
