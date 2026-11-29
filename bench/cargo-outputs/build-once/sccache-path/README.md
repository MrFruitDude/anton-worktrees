# Worktree-local build-script paths with sccache

Stock Cargo and Mozilla sccache 0.20.1 both reported the correct private
`OUT_DIR` in two ordinary, independently built worktrees. The executable's
path matched Cargo's own `build-script-executed.out_dir` and the contents
of the build script's generated file in all four checks.

| Arm | A | B |
| --- | --- | --- |
| Stock Cargo | Own worktree path | Own worktree path |
| Default sccache | Own worktree path, Rust miss | Own worktree path, Rust miss |

The sccache counters advanced from zero to one and then two Rust misses.
The cache recorded two writes, zero hits and zero compile failures. The
fixture used Cargo 1.100.1, the same vendored `siteprobe 1.0.0` build script
and consumer as the direct fingerprint-reuse experiment, a private empty
local disk cache, an isolated Unix socket, and default settings. The daemon
stopped at the end. This result covers the fixture's default behavior.
It does not qualify additional path normalization.

## Upstream attachment point

- Rust key generation reads rustc dep-info, including generated inputs and
  environment dependencies, then hashes their contents or values. Here the
  generated file contains the worktree-specific path and the crate reads
  `OUT_DIR`, so these inputs differ across worktrees. [Input discovery](https://github.com/mozilla/sccache/blob/v0.20.1/src/compiler/rust.rs#L2097-L2109) · [Key inputs](https://github.com/mozilla/sccache/blob/v0.20.1/src/compiler/rust.rs#L2208-L2240)
- `CompilerHasher::get_cached_or_compile` obtains the compiler-generated
  key and resolves declared output paths against the requesting compile's
  cwd. It looks up that key through `CacheStorage::get` and extracts the
  declared files only on a hit. A future local reflink materializer belongs
  at this extraction boundary, with the same key, outputs, misses and
  fallback behavior. [Key, lookup and hit extraction](https://github.com/mozilla/sccache/blob/v0.20.1/src/compiler/compiler.rs#L596-L705)
- The corresponding publication point is the successful, cacheable compile
  branch, where sccache gathers declared outputs and stores them under
  the same key. A reflinkable representation would keep per-output data in
  a sealed local cache, with fresh inodes and atomic destination publication.
  The current disk cache's `get_path` returns the serialized archive.
  `CacheRead::extract_objects` decodes individual entries, usually into
  private temporary files that it renames into place. That archive path
  cannot serve directly as a donor for a single output. [Publication](https://github.com/mozilla/sccache/blob/v0.20.1/src/compiler/compiler.rs#L815-L850) · [Disk storage](https://github.com/mozilla/sccache/blob/v0.20.1/src/cache/disk.rs#L168-L186) · [Extraction](https://github.com/mozilla/sccache/blob/v0.20.1/src/cache/cache_io.rs#L138-L179)

[Raw results](results.json) · [Runner](run.py)
