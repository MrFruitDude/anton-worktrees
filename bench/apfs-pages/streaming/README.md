# Streamed Git blobs on APFS

**Cold-on-demand is the relevant result for an uncached first request.** The streamed variant saved 6.0% of retained disk space and 7.3% of device writes against packaged T3, with 2.84 times the reads. Its all-in wall time rose from 4.10 to 6.86 seconds. Proactively preparing every seed reduced retained space to 78.90 MiB, but its measured window was still slower than native T3. Release remains unchanged.

The streamed prototype cut writes for four private seed warms from **56.74 to 26.71 MiB**. Both variants occupied **20.125 MiB** of physical data for the two changed files across the source, seeds and twelve worktrees. The original stream implementation consumed more CPU.

| Mean over two reversed-order pairs | Git-materialized page oracle | Stream verified blobs |
|---|---:|---:|
| Four warms, virtual-device writes | 56.74 MiB | 26.71 MiB |
| Four warms, virtual-device reads | 54.16 MiB | 54.16 MiB |
| Four warms, child CPU | 0.521 s | 0.853 s |
| Twelve creates, child CPU | 1.191 s | 1.280 s |
| Whole private volume after edits, over empty | 75.895 MiB | 75.855 MiB |

Every command had its own flushed, calibrated image-device counter interval. File validation between commands is outside those intervals. The fixture, SHA, physical-offset control, content, dirty status, blank index and metadata checks are the same as the preceding qualification. All 24 timed streamed worktrees passed. Read counters include the measurement's flush and instrument queries where applicable and reflect this host's cache state. One local shim compilation overlapped the latter part of this first series. Wall times were variable. [Command-level results](results.json) · [Earlier qualification](../README.md)

## Packaged T3, all seed work charged

The same packaged T3 executable handled all twelve requests in every arm. On the Mac mini, native T3 started cold once and served eleven cache hits, including the first encounters with the three sibling revisions. Anton needs a distinct sealed seed per revision. In the cold-on-demand arms, the first request at each revision used stock Git, the explicit warm ran next, and the next two requests hit the seed. Each run recorded exactly four misses and eight hits. The proactive arms warm just before the first request at each revision and charge those four warms in the measured window.

| Schedule and method | Final MiB | Read MiB | Write MiB | All-in wall s | RPC-only wall s | Server-lifetime CPU s |
|---|---:|---:|---:|---:|---:|---:|
| Native T3 cache (cold series) | 194.38 | 101.12 | 148.32 | 4.10 | 4.09 | 13.65 |
| Git oracle, first request cold | 182.81 | 292.01 | 167.25 | 7.34 | 6.74 | 19.42 |
| Stream, first request cold | 182.81 | 287.00 | 137.45 | 6.86 | 6.23 | 18.67 |
| Native T3 cache (prewarm series) | 194.32 | 49.15 | 148.19 | 3.71 | 3.71 | 12.73 |
| Git oracle, warm before first request | 78.90 | 390.97 | 62.62 | 7.20 | 6.63 | 19.34 |
| Stream, warm before first request | 78.90 | 390.97 | 32.80 | 7.08 | 6.40 | 19.11 |

Means of two runs per row on the same Apple M1 Mac mini, macOS 27.0.1, Apple Git 2.54.0. Each series reversed the order for the second run. Even native T3's read counters differed between series, so the controls are shown separately. The same T3, Rust shim and qualifier binaries were used throughout. [Cold-first RPC pairs](cold-rpc.json) · [Proactive RPC pairs](prewarm-rpc.json)

All-in wall time starts before the first request or seed warm and ends when the twelfth RPC and any required readiness wait complete. RPC-only time is the sum of twelve actual client requests, excluding explicit warm operations. CPU covers the entire disposable server lifetime, including auth, recorded Git descendants, RPC clients, warm helpers and counter probes. Device counters cover the twelve-request window, including the four Anton seed builds or native background warming. Repository setup, registration and server startup precede that device interval. Each arm used a fresh private image and profile. Settings were read back and the actual checkout path was verified. This tests the headless worktree RPC. UI rendering and thread-open latency were outside the timing interval.

## Private update

1. Resolve the donor and target through Anton's guarded checkout identity under the per-repository lock. Clone the sealed tree into private staging, then unseal that copy. Require a portable, collision-free tree and raw checkout semantics. Filters, Git links and checkout-dependent transformations keep the existing Git path.
2. Limit candidates to eight same-path, same-mode regular files and 64 MiB of old data. Require 256 KiB through 16 MiB per file, a dense single-link file, ordinary flags, no extended ACL or xattrs, and a no-follow file descriptor. Query Git's target object sizes first. A size change stays with Git.
3. Stream eligible target blobs through one native Git batch process. Validate each header and byte count. Hash the old bytes and the incoming bytes with Git's `blob <length>\0` framing and the repository's SHA-1 or SHA-256. Buffer only differing 4 KiB runs, at most one quarter of a file and 1 MiB per candidate. A dense change stays with Git.
4. After both OIDs match, patch the private clone and independently reread its entire contents to verify the target Git OID. Update a temporary index with only those verified entries. Native two-tree Git handles every other path. Check the streamed files' inode, mtime and ctime after Git returns, then publish a separate fresh blank-stat index and seal the tree.

The trusted inputs are the locally resolved Git objects, a compatible Git-written donor, a privately owned cache, and the existing same-user trust boundary. This path has no disk-resident target oracle. Raw blobs equal checkout bytes only inside the restricted eligibility policy. The byte-hash verification inherits the security properties of Git's selected object format. Full Git materialization remains necessary for transformations and unsupported file shapes.

Negative probes passed for a SHA-256 repository, a dense rewrite, file growth, shrinkage, a mode flip, an external symlink, a change to tracked attributes and CRLF conversion from repository configuration. An intentionally corrupted byte in the Git batch response caused a digest failure before publication. The donor remained unchanged, no staging residue survived, and a subsequent uncorrupted warm matched native Git. The oracle-replacement corpus also exercised SHA-1. [Adverse-case results](guards.json)

## CPU investigation

The pinned SHA-1 crate selects its software compressor on AArch64 and the SHA-256 crate's AArch64 backend is optional. The initial implementation also issues two private-file reads per 4 KiB over an accepted file, one for comparison and one for independent post-write verification. The follow-up implementation reads 256 KiB windows, compares unequal windows at 4 KiB boundaries, and calls macOS CommonCrypto for all three Git OID checks. For these two files this changes 5,100 positioned read requests per transition to 82, assuming ordinary full reads. Git still delivers the complete blob stream and all three hashes still cover all 10,436,691 bytes. It keeps the patch byte limit and readback verification. The use of a specific CPU instruction inside the operating system library has not been traced.

On two reversed-order native Mac mini trials, all four warms used **0.646 and 0.646 CPU seconds** in the original stream build and **0.582 and 0.580 seconds** in the buffered CommonCrypto build. The same input objects and complete output/metadata checks were used in all four arms. The combined change saved 10.1% CPU in this test. [Matched CPU trials](buffered-cpu.json) · [Buffered negative probes](buffered-guards.json)

On a second Mac (macOS 27.2.1), Git-created file metadata included the `com.apple.provenance` extended attribute. The conservative eligibility policy skipped streaming, and the native Git replacement matched content, index, dirty status and metadata on a SHA-256 fixture. This is a real limit on the optimization's coverage. [MacBook fallback](xattr-fallback.json)

## Reproduce

Apply the preceding qualification's three patches to the disposable pinned source, then apply the stream patch. Run `cargo build --release --locked --bin qualify --bin strata-worktrees` and supply that build to the scripts below. The paired RPC harness launches private loopback servers and uses a disposable project, profile and HOME. All output filenames must be new.

```sh
git apply "$proof/streaming/stream.patch"
cargo build --release --locked --bin qualify --bin strata-worktrees
python3 "$proof/streaming/guards.py" target/release/qualify guards.json
python3 "$proof/streaming/stream_bench.py" target/release/qualify cli.json
cp target/release/qualify original-qualify
git apply "$proof/streaming/buffered.patch"
cargo build --release --locked --bin qualify --bin strata-worktrees
python3 "$proof/streaming/guards.py" target/release/qualify buffered-guards.json
python3 "$proof/streaming/cpu_compare.py" original-qualify target/release/qualify buffered-cpu.json
python3 "$proof/streaming/rpc_compare.py" "$T3_BINARY" "$NODE_BINARY" prewarm-rpc.json target/release/qualify target/release/strata-worktrees --order stream native oracle oracle native stream
python3 "$proof/streaming/rpc_compare.py" "$T3_BINARY" "$NODE_BINARY" cold-rpc.json target/release/qualify target/release/strata-worktrees --order cold-stream native cold-oracle cold-oracle native cold-stream
```

The applicable patches, results and reproduction scripts are listed in [the checksum manifest](../final-manifest.sha256). The CLI and packaged RPC have different process boundaries. Compare RPC results only within a matched RPC run. A packaged RPC with prewarmed Anton seeds represents a deliberately orchestrated configuration and does not establish release-default performance.
