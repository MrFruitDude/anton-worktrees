# Packaged T3 .5465 on a Mac mini

Stock Git finished checkout plus first status fastest on these eight large source files. Anton RC7 and T3’s built-in cache both served every prepared worktree. Each run used the downloaded Apple Silicon releases, Homebrew Git 2.52.0 and a fresh private APFS profile. [Release](https://github.com/pingdotgg/t3code/releases/tag/v0.1.14-nightly.20261130.5465) · [Executable and fixture hashes](checkouts.json)

![Two block medians for checkout plus first status and for opening an existing thread](comparison.png)

| Route | Verified warm hits | Cold checkout + first status, blocks 1 / 2 | Median warm checkout + first status, blocks 1 / 2 | Median warm thread open, blocks 1 / 2 |
| --- | ---: | ---: | ---: | ---: |
| Stock Git | 0/6 | 176 / 177 ms | 170 / 178 ms | Unmeasured |
| T3 cache | 6/6 | 212 / 226 ms | 201 / 204 ms | 43.2 / 42.6 ms |
| Anton RC6 | 0/6 | 216 / 217 ms | 245 / 229 ms | 46.4 / 43.3 ms |
| Anton RC7 | 6/6 | 217 / 214 ms | 248 / 233 ms | 41.9 / 44.7 ms |

The checkout run used two reversed blocks, one fresh profile per route and block, and one cold and three warm creates per profile. Each cache hit shared all eight source file clone IDs with its cache. RC7 also recorded the expected seed hit. All 32 checkouts matched branch, commit, index, modes and file contents. A local edit was detected and isolated in each profile. The combined timer includes a real create RPC and the first external Git status. RC7's separate, synchronous seed preparation took 62 and 67 ms. [Checkout observations](checkouts.json)

A separate browser run used four synthetic threads with 80 messages apiece. Across six fresh profiles, all 72 measured clicks opened the correct URL and displayed the last message. The ordering of RC7 and built-in navigation latency changed between blocks. [Browser observations](ui.json) · [Browser method](../ui/README.md)

## Staging while the server was active

Each of 18 further warm worktrees staged a new file with Git, then changed its working copy again. All 18 preserved both versions, immediately and after 1.5 seconds. The native add finished 19 to 71 ms after the response. Git Trace2 recorded a second forced index refresh in 16 of these observation windows, starting 188 to 850 ms after the response. All 16 completed successfully. The check used stock, the T3 cache and RC7, with two profiles and three warm worktrees per route. It covers this interleaving and Git version. [Staging observations](staged.json) · [Probe](staged.py)

The .5465 Git driver uses synchronous filesystem calls for the delayed index swap. It still runs the initial index refresh before returning. The two nightly measurements were taken at different times. [Upstream source](https://github.com/pingdotgg/t3code/blob/4d01919e679c3e0b8bb2be4f819b1a057d393286/apps/server/src/vcs/GitVcsDriverCore.ts#L6490-L6578) · [Earlier .5452 trials](../README.md)

## Reproduce

Use the same eight-file fixture builder, binaries and private installation procedure as the earlier comparison. Pass the .5465 binary to the checkout runner with `--include-stock`. Run the browser and staging probes separately with the same six required path arguments. Each run needs a new output path. [Checkout runner](../run.py) · [Browser runner](../ui/run.py) · [Chart source](chart.py)
