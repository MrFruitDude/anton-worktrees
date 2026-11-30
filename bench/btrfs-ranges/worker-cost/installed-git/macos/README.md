# Installed Git identity on macOS

Released RC6 reported a successful standalone warm on APFS, but the installed Git adapter missed the seed. Downloaded RC7 and source-built RC7 both hit the seed from either invocation path.

| Build | Warm via standalone binary | Warm via installed command |
| --- | --- | --- |
| Released 0.2.0-rc.6 | `warm=true`, no trace hit | `warm=true`, one `seed-hit` |
| Released 0.2.0-rc.7 | `warm=true`, one `seed-hit` | `warm=true`, one `seed-hit` |
| 0.2.0-rc.7 from source | `warm=true`, one `seed-hit` | `warm=true`, one `seed-hit` |

Each arm used a fresh profile and an ordinary APFS repository with one deterministic 256 KiB asset. The launcher aliased the same executable as the installed Git adapter, and the standalone binary was on a separate inode. The adapter preceded Homebrew Git 2.52.0 and Apple Git 2.54.0 in `PATH`. In both comparisons, all four real `git worktree add --detach` calls preserved HEAD, bytes, executable-bit state, and a clean first status. Git reported the same-size edit after restoring the exact mtime, and the source retained its original bytes in each case.

The exact regression passed with `STRATA_REQUIRE_NATIVE=1` on the Mac mini (M1, macOS 27.0.1 build 26A434, APFS). The full native suite also passed all 21 tests. The MacBook timed out over SSH, so the qualification used the Mac mini. A stub recorded launchctl calls in each disposable home.

## Reproduce

Use APFS, Homebrew Git and Apple Git. Extract the downloaded ARM64 release archives into separate private directories, then run `/opt/homebrew/bin/python3 /path/to/run.py rc6/strata-worktrees rc7/strata-worktrees`. The release tags were `v0.2.0-rc.6` at `a483149a6e696d76bbc95dd9cfcd1e3b5a7850b9` and `v0.2.0-rc.7` at `38746761fb885b465e1df94e111166f3e50d8563`.

For the source comparison, stage the released RC6 binary alongside the RC7 source. The source snapshot was `5cf0cdf92ac033d13bae085982616db33ac4eea4`, with the fix at `38746761fb885b465e1df94e111166f3e50d8563`. The tested Cargo manifests, Rust sources and tests had identical Git tree entries at both commits. The captured run used locked, offline vendored dependencies and private Cargo build directories.

```sh
export TMPDIR="$(mktemp -d "${TMPDIR:-/tmp}/anton-installed-git-test.XXXXXXXX")"
export READY_TEST_TMP="$TMPDIR" STRATA_REQUIRE_NATIVE=1
cargo test --offline --locked --test install standalone_warm_uses_the_same_git_as_the_installed_adapter -- --exact --nocapture
cargo test --offline --locked
cargo build --offline --locked --release
/opt/homebrew/bin/python3 /path/to/run.py /path/to/rc6 ./target/release/strata-worktrees
```

[Run harness](run.py), [downloaded release results](released-results.json), [release archive and binary SHA-256](released-sha256.txt), [source-build results](results.json), [native tests and host](native-tests.txt), [source and binary SHA-256](source-and-binary-sha256.txt).
