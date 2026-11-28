# Warm seed donor comparison

One-shot, low-priority A/B on Linux 7.2.15, Btrfs, Git 2.56.0. Four randomized pairs per worktree count; each fixture has 128 × 256 KiB files (32 MiB). The runs used isolated homes and private seed caches, and did not run global sync. Allocation is the union of unique, unencoded, non-inline FIEMAP extents. Device I/O counters were unavailable in the user systemd scope.

| Worktrees | Build | Median prepare | Median warm | New allocated bytes after warm (four runs) |
|---:|---|---:|---:|---|
| 4 | parent `08b7c4b` | 793 ms | 1,323 ms | 32.01 MiB each |
| 4 | donor `00d06ef` | 877 ms | 460 ms | 18.76, 0.01, 0.01, 0.01 MiB |
| 12 | parent `08b7c4b` | 799 ms | 937 ms | 32.01 MiB each |
| 12 | donor `00d06ef` | 1,122 ms | 1,178 ms | 0.01, 0.01, 31.51, 3.76 MiB |

All target worktrees retained full seed payload extent overlap: 128 MiB total at four trees, 384 MiB at twelve. The parent build shared none of its target payload extents with the source checkout. With the donor build, source-to-target shared overlap varied by run: 53–128 MiB at four trees, 6–384 MiB at twelve. The corresponding allocated-byte reduction varied with that donor hit rate. A full-hit run avoided about 32 MiB of additional allocation for this fixture.

The donor checks at most 32 MiB of candidate bytes and has a 250 ms elapsed-time budget, checked between bounded operations. A single kernel dedupe ioctl cannot be interrupted, so 250 ms is a soft budget, not a hard wall-clock limit. This sample shows inconsistent warm latency and allocation under host contention: it does not establish a latency improvement or a reliable hit rate. The 12-tree candidate median was 241 ms slower than its parent control; the 4-tree median was 863 ms faster. Larger controlled repetitions are needed before making a no-regression claim. No device read/write improvement is established here.

Reproduce/raw evidence: [`seed-warm-comparison-parent-4.json`](seed-warm-comparison-parent-4.json), [`seed-warm-comparison-head-4.json`](seed-warm-comparison-head-4.json), [`seed-warm-comparison-parent-12.json`](seed-warm-comparison-parent-12.json), [`seed-warm-comparison-head-12.json`](seed-warm-comparison-head-12.json). Frozen binary SHA-256: parent `fd693d446fef95dbd14923640cf68984f63bd302df2028ec1620f83f51123fab`; donor `a845947a4b17aca8a1e84be65e0f713a1aea8613a729cb0f9990e463c93c53e9`.
