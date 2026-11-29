# Strict-provenance APFS checkout study

Forty T3 worktrees per route on one Apple Silicon MacBook with macOS 27.2.1, Homebrew Git 2.55.0, Homebrew Python, Node 25.2.1 and packaged T3 nightly `.5399`. Each route started with an empty cache, used a separate disposable 8 GiB APFS image and kept all 40 worktrees through final measurement. Stock and Anton used T3's default cache-off setting. The built-in route enabled `fastWorktreeCheckout` in its disposable profile.

## Results

| Route | APFS bytes above empty | Stock ÷ route | Create RPC, cold / repeat median | First Git status, cold / repeat median |
| --- | ---: | ---: | ---: | ---: |
| T3 stock | 5,429,858,304 | 1.00× | 2,111 / 3,002 ms | 27 / 95 ms |
| T3 built-in | 550,150,144 | 9.87× | 3,107 / 1,812 ms | 141 / 30 ms |
| Anton exact | 550,072,320 | 9.87× | 2,761 / 2,362 ms | 135 / 26 ms |
| Anton strict provenance | **434,429,952** | **12.50×** | 2,868 / 2,679 ms | 180 / 27 ms |

The candidate saved 115,642,368 B (21.02%) against Anton exact and 115,720,192 B (21.03%) against T3 built-in. It shared 3,343 source files into its seed, covering 109,452,495 logical bytes. Each cache route used a native first checkout and had 39 verified repeat hits with 234,039 seed-to-worktree clone matches. The candidate also had 130,377 source-to-worktree clone matches. [Validated summary](summary.json) · [Stock](stock.json) · [Built-in](builtin.json) · [Exact](exact.json) · [Candidate](candidate.json)

| Route | Cache observed ready after first RPC | Explicit warm wall / child CPU |
| --- | ---: | ---: |
| T3 stock | N/A | N/A |
| T3 built-in | 2,803 ms | Unmeasured |
| Anton exact | 2,352 ms | 2,216 / 961 ms |
| Anton strict provenance | 10,195 ms | 10,014 / 4,544 ms |

The initialized source and profile already occupied 164.61 MB above the empty volume in the candidate trial. A tenfold reduction from the built-in cache’s 550.15 MB would allow only 55.02 MB in total. With that source and profile held fixed, even zero additional allocation for all 40 worktrees would cap the improvement over T3 at 3.34×. The measured 12.50× comparison uses ordinary Git as its baseline. [Baseline and final counters](candidate.json)

## Test coverage

All 160 worktrees passed HEAD, branch, registration, index entry, byte and permission checks. Every arm detected and restored an in-place edit with native Git. A separate two-writer test edited the same clone-backed file simultaneously in the source and repeat checkout. Git detected both edits, the seed and first checkout kept their original bytes, and both edited trees restored clean. [Concurrent-edit evidence](concurrent-edits.json)

The candidate shares file data when source and Git's private checkout agree on bytes, filesystem metadata and permitted provenance. It accepts a readable, bounded `com.apple.provenance` only on byte-for-byte equality and rejects other attributes, including hidden compression and resource forks. The fixture and linked trees kept their provenance attributes. The MacBook native suite passed 29 tests, with the real compressed resource-fork case passing in a separate run. Native coverage includes a failed accelerator falling back once, normal Git dispatch, hook behavior, fresh checkout timestamps and independent edits. [Patch](strict-provenance.patch) · [Native suite](native.log) · [Real compression test](real-compression.log)

Hosted macOS arm64 and Intel jobs initially failed the acceleration-required test for base `63300b5` with `APFS seed unavailable`. On the MacBook the unmodified base reproduced the failure via `/var/folders` and passed when TMPDIR used its canonical `/private/var` path. The candidate canonicalizes the private cache path and passes the native test locally with ordinary TMPDIR. Hosted checks passed at `849fa7a` and on the `v0.3.0-alpha.3` native matrix, including macOS arm64 and Intel acceleration qualification. The four measured APFS production source files match the released sources byte for byte. The capacity and timing figures come from the measured RC4 candidate executable. [Earlier CI and local controls](ci-reproduction.log) · [Resolved hosted CI](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46204291158) · [Alpha.3 native matrix](https://github.com/MrFruitDude/anton-worktrees/actions/runs/46207777734)

## Method

Capacity is APFS container used bytes after the 40th checkout, minus used bytes on the remounted empty image. It includes the source clone and Git objects, T3 profile database, cache and all linked worktrees and indexes. T3's disposable HOME is on the host volume. Disposable XDG paths are inside the measured image. The cold operation is the first create RPC in an unprepared profile. Repeat medians cover requests 2 through 40. First status times measure native `git status --porcelain=v1 --untracked-files=all` immediately after each RPC. Cache-ready time starts at first RPC completion and includes first status. Explicit warm CPU sums user and system CPU for the Anton warm command and its children. The built-in cache has no separately timed warm subprocess and stock does no cache preparation.

Each route has one trial, and the MacBook was in normal use. The protocol starts with empty application caches. OS caches were left as-is. Timing is descriptive. Capacity is retained allocation, and the harness did not measure transient filesystem writes or physical device I/O. The fixture contains 6,001 regular tracked files and 114,354,961 logical bytes.

## Reproduce

Use the public pinned fixture and verified packaged T3 inputs. The fixture builder can regenerate the exact tree and tracked manifest with its own commit and bundle bytes. Omit `--fixture-bundle` for such a rebuild. Build Anton exact from `ca43300bcec8f8c72829fcc3ee4c5fbdb619318e`. Build the candidate from `63300b5` with `strict-provenance.patch` applied. Run `cargo build --release --locked` in each worktree. The cache-off stock and built-in arms use no Anton shim. Their CLI requires an RC4 binary only for the harness version and digest check. [T3 and fixture inputs](../../checkout-macos-rc3/README.md)

```sh
RESULTS="$(mktemp -d)"
run_trial() {
  /opt/homebrew/bin/python3 capacity.py \
    --t3 "$T3_BIN" --t3-archive "$T3_ARCHIVE" \
    --anton "$1" --anton-sha256 "$(shasum -a 256 "$1" | cut -d ' ' -f 1)" \
    --fixture "$FIXTURE" --fixture-bundle "$BUNDLE" \
    --scratch "$SCRATCH" --output "$RESULTS/$2" --arm "$3" --expected-shares "$4" \
    --node /opt/homebrew/bin/node --path /opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin
}
run_trial "$CANDIDATE_BIN" candidate.json anton 3343
run_trial "$EXACT_BIN" exact.json anton 0
run_trial "$EXACT_BIN" stock.json stock 0
run_trial "$EXACT_BIN" builtin.json builtin 0
/opt/homebrew/bin/python3 concurrent_edits.py "$CANDIDATE_BIN" "$FIXTURE" "$SCRATCH" > "$RESULTS/concurrent-edits.json"
/opt/homebrew/bin/python3 summarize.py --results-dir "$RESULTS" > "$RESULTS/summary.json"
/opt/homebrew/bin/python3 summarize.py --results-dir "$RESULTS" --check
```

Run these commands from this directory with an isolated APFS scratch directory. The capacity harness detaches and removes its own images. For the concurrent edit check, provide scratch on a disposable APFS volume with the user's effective group. Candidate and exact used harness SHA-256 `6d1d9ede0cd2307f9c96761444ab5ff79cfc4de885f475c8654bea97363420f6`, before the harness exposed `--arm`. The added argument selects the route, and the stock branch asserts the checkout cache stays empty. [Runner](capacity.py) · [Summary validator](summarize.py)
