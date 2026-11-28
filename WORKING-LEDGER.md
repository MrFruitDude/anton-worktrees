# Anton Worktrees qualification

The target is at least 10× less physical storage on representative repeated Git worktrees, with independent writes and normal reads. A file’s byte length is part of its contents as seen by an application. Shared disk blocks reduce allocation while preserving that length. For N identical copies, a single shared payload gives at most N× savings before metadata and the object store. Unique bytes and physical metadata set the floor for each workload.

| Requirement | Evidence or remaining work |
| --- | --- |
| Lossless and native Git compatibility | The reference implementation checks independent edits, symlinks, file modes, dirty and staged changes, open descriptors, hooks, uninitialized submodules and bypass of unsupported configurations. The Rust binary must pass its own native checks before rollout. |
| At least 10× on repeated worktrees | APFS reference: 13.51× for the entire repo with 40 linked worktrees. Btrfs reference: 10.15× for tracked file extents across the main checkout and 12 divergent T3 worktrees. Denominators differ. See the raw data in bench/results. |
| Linux and macOS, automatic, invisible in T3 | Existing user timers and LaunchAgents run the reference deployment. Qualify the single Rust binary, Git forwarding, discovery, upgrade and uninstall. |
| Entire production implementation in Rust | Port native creation, Btrfs sharing, registry, discovery, dispatch and OS installation. Keep alternative languages as benchmark or reference implementations. |
| Compare Rust, Swift and another language | 72 independent C/Rust/Go/Swift copy and clone trials completed on the same 39.9 MB payload. C had the lowest observed clone median on both hosts. Mac medians were within 0.23 ms. Linux variation was large. [Methods and samples](bench/results/language-independent.md). |
| Less disk traffic and compute | Measure creation, ordinary access, edits and maintenance. Separate logical I/O, attributed storage I/O and total device I/O. Keep losers and idle costs in the results. |
| T3 thread opening and speed | 160 warm Linux browser opens completed with matched synthetic transcripts. Final stock median matched the shared trials. [Method and samples](bench/results/thread-open-linux.md). Measure the Rust executable directly. Existing create/status results include Mac regressions. Include startup, cold/warm access, active maintenance and tail latency before claiming no user-visible penalty. |
| Easy package and integration | Ship versioned standalone native binaries, checksums and a source build. Keep installation outside thread opening and preserve existing native Git workflows. |
| Public repository and Easter egg | Renamed the same public repository to [Anton Worktrees](https://github.com/MrFruitDude/anton-worktrees). GitHub redirects the old URL. The CLI, state paths and service identifiers keep their existing names for upgrades. |
| T3 PR, chart and requested authorship | Storage PNG and its reproducible input exist in bench. Hold the upstream PR while speed or compatibility is unqualified. Gemini 4 Neon is the requested author for the public README and PR at that milestone. |
