# Packaged T3 nightly .5452 with Anton discovery

Four disposable T3 profiles ran in stock Git, stock Git with Anton maintenance, Anton maintenance, stock Git order on one Linux x86-64 Btrfs host. T3 was the packaged `0.1.14-nightly.20261129.5452` build. Each profile had its own T3 state, HOME, XDG paths, repository, and headless Chromium profile. The loopback browser opened four synthetic threads with 12 messages each and then revisited them 36 times. Each timer ran from a sidebar click to the expected transcript marker becoming visible. Every click also checked the resulting thread route. No provider turns were started. [Runner](run.py) · [Raw observations and hashes](results.json)

All 16 authenticated `vcs.createWorktree` calls each ran one native Git worktree add. Every checkout passed branch, HEAD, tracked content and mode checksum, and clean-status checks. Checksums matched across profiles. T3 did not advertise the fast-checkout capability in these runs.

In each Anton profile, the runner watched the source checkout and T3's generated worktree parent after Git created three same-revision worktrees and one divergent worktree. The registry started empty. The first `maintain` call enrolled the common repository and completed the discovery cursor for both watched roots. Maintenance reached idle after four calls, before browser timing. Btrfs accepted 8,355,840 logical bytes per Anton profile. FIEMAP verified sharing for the matching sample extents. The stock samples stayed independent and the divergent sample stayed distinct in every profile. The byte count measures logical kernel work.

| Profile | First visits | Median ms | p95 ms | Revisits | Median ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Block 1 stock | 4 | 226.5 | 754.5 | 36 | 77.8 | 89.4 |
| Block 1 Anton | 4 | 199.0 | 712.3 | 36 | 69.5 | 78.7 |
| Block 2 Anton | 4 | 220.4 | 642.4 | 36 | 70.3 | 113.6 |
| Block 2 stock | 4 | 232.0 | 718.7 | 36 | 73.1 | 81.7 |
| Stock pooled | 8 | 229.4 | 754.5 | 72 | 75.2 | 87.9 |
| Anton pooled | 8 | 220.4 | 712.3 | 72 | 69.8 | 99.0 |

The Anton profiles had lower median revisit times in both blocks and a higher pooled revisit p95. The p95 uses nearest rank. The first visit in each profile includes initial interface load. Revisits are repeated observations within two profiles per arm. One-minute host load ranged from 4.14 to 6.03 on six logical CPUs. This sample establishes that the packaged UI worked after discovery and maintenance. It has insufficient independent profiles to establish a general latency change.

## Reproduce

The T3 archive matched its release checksum. The extracted executable matched the archive member. The runner checks the archive, T3 executable, and Anton candidate against the recorded identities. It reuses the [historical qualification harness](../../../results/t3-linux-5399/harness/qualify.py) and [thread fixture and checksum helpers](../../../thread_open_holdout.py).

```sh
python3 -B bench/discovery-mount/leaf-markers/ui/run.py \
  --t3 "$EXTRACTED_T3/t3" --archive "$T3_ARCHIVE" --anton "$ANTON_BINARY" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```
