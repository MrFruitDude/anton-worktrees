# Native Git index experiments on APFS

On 6,001 public T3 source files, recording real checkout metadata in Git's index reduced the cost of first status on some requests. Both implementations increased the time to create a worktree in the packaged T3 app. Neither is part of the Anton release.

| Experiment | Git CLI create + first status | Anton CLI create + first status | T3 stock RPC | T3 built-in cache RPC | T3 with Anton RPC | Anton warm RPC hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Clone each file while Git checks it out | 813 ms | 1,624 ms | 969 ms | 201 ms | 1,938 ms | 18/18 |
| Clone the tree, then record final inodes in Git | 891 ms | 1,451 ms | 958 ms | 191 ms | 1,559 ms | 7/18 |

Each row has its own controls. The CLI figure is the median of six create-plus-status measurements. Each T3 figure is the median of six profile medians, each covering three timed warm requests on one persistent connection. All cold and warm RPC creates had the expected checksum and clean status, 144 across the two studies. The last two per-file control profiles were collected after a server restart. Warm requests that fell back to stock Git count toward the bulk result. APFS clone evidence distinguished real hits from fallback. The bulk arm took longer than T3's built-in cache in every block.

Both prototypes use an experimental Git 2.55.0 helper to write index stat entries for the actual destination inodes. The bulk arm gives the tree fresh timestamps, then checks the index timestamp second before publication. Crossing the boundary triggers native Git fallback. It served three of six standalone requests from the seed. The per-file arm served all six. First status medians were 413 ms for the per-file arm and 806 ms for bulk, versus 444 and 508 ms for their respective standalone Git controls.

The timestamp probe edited nine tracked files per checkout while preserving their sizes and mtimes. Default Git detected all nine in each of the twelve worktrees. With later overrides of the Git stat settings, detection depended on file and index timestamps. At two start times the per-file arm detected fewer edits than its stock control. Bulk had one actual hit and two native fallbacks in this probe. Compatibility and timing both constrain use in T3.

## Reproduction and data

The [public fixture builder and packaged test setup](../results/checkout-macos-rc2.md) pin the 114,354,961-byte tree, MacBook Pro, Git and T3 nightly. In separate private source directories, apply each pair of patches to Git v2.55.0 and Anton commit 5111f1b. Build Git first, then build Anton with the absolute path to that Git executable in the ANTON_LAB_GIT environment variable. Both executables are research builds. The ordinary Git control uses Homebrew Git. Per-file Git helper SHA-256 is dc50a1308bad1701bd8a4671656c8003c2d27567d3033f9182dca221f2fc95aa. Bulk Git helper SHA-256 is 711f5cd7ff40b053de98670b0c71755bc7fcb650149610be9574ea29b9dc70db. The raw files include Anton executable digests and timings.

| Variant | Sources | Measurements |
| --- | --- | --- |
| Per-file | [Git helper](per-file/git-2.55.0.patch), [Anton](per-file/anton-rc2.patch) | [CLI](per-file/cli.json), [packaged RPC](per-file/rpc.json), [timestamp probes](per-file/timestamp-boundary.json) |
| Bulk | [Git helper](bulk/git-2.55.0.patch), [Anton](bulk/anton-rc2.patch) | [CLI](bulk/cli.json), [packaged RPC](bulk/rpc.json), [timestamp probes](bulk/timestamp-boundary.json) |
