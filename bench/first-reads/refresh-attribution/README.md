# Why T3 returns a repeat checkout sooner

On the Mac mini, Git's foreground index refresh explained **80.5% to 85.9% of the latency gap** between T3's cache and Anton across six matched repeat requests. Both paths issued the same command before returning the worktree. T3 filled the Git index with file metadata from the new checkout. Anton left those fields blank so Git would verify the new files. The Git trace recorded zero files scanned on every native cache hit and all 6,001 on every Anton hit.

| Median in the traced profiles | T3 cache | Plain Anton | Anton first handoff |
| --- | ---: | ---: | ---: |
| Repeat checkout RPC | 270 ms | 1,894 ms | 1,281 ms |
| Foreground Git refresh inside the RPC | 9 ms | 1,385 ms | 858 ms |
| Remaining time in the RPC | 261 ms | 509 ms | 423 ms |
| First external Git status after the RPC | 33 ms | 31 ms | 31 ms |
| Confirmed repeats | 6 | 6 | 2 |

The first handoff gave the destination the inodes Git had just written. This let Git scan the same 6,001 files faster. The table counts only the first claim per profile for this variant. Later checkouts used the normal clone path. The residual includes checkout, metadata changes and other T3 work. Individual residual stages were not timed. The three ordinary repeat requests in the separate untraced profile had median RPC times of 302 ms with T3's cache and 1,868 ms with Anton. [All request and process observations](phases.json) · [Summary calculations](summarize.py)

## Method

The experiment used T3 nightly `.5413`, Homebrew Git 2.52.0, macOS 27.0.1 and the M1 Mac mini. Nine fresh profiles each made a cold request and three repeat requests. The two traced blocks reversed arm order. Each route also ran once without tracing. The same writer-prototype binary served both Anton arms, with the first-inode handoff switched off or on. Every expected hit and all 6,001 tracked files were verified, along with branch, clean status, peer isolation and restore. The source fixture held 114,354,961 bytes. The MacBook data in the [earlier first-read study](../README.md) is a separate experiment.

Each traced profile placed Git Trace2 settings in its own disposable home. This kept Anton on its accelerated path. The analyzer matched start and exit timestamps for `git update-index -q --refresh --force-write-index` inside the measured RPC and excluded refreshes using an alternate index. All six matched plain/native repeats had one foreground refresh each. The percentages subtract the native refresh from Anton's refresh and divide by the RPC difference for the same repeat position in the same block. Trace2's scan count is a Git entry count. It does not measure physical device traffic. [T3 refresh implementation](https://github.com/pingdotgg/t3code/blob/e5e6ac0e2c6d464db7280af67f343e10c6b621d7/apps/server/src/vcs/GitVcsDriverCore.ts#L6488) · [T3 cache index preparation](https://github.com/pingdotgg/t3code/blob/e5e6ac0e2c6d464db7280af67f343e10c6b621d7/apps/server/src/vcs/worktreeCheckoutCache.ts#L300)

## Can an aged standby close the gap?

Claude Opus 5.5 proposed preparing a checkout with verified stat data at least one second before a request, then handing over the same inodes. We tested the proposed Git behavior in isolation. Native Git prepared the standby's index, the original metadata matched at claim, and `git worktree move` preserved the tracked inode. After the normal index refresh, both the aged and fresh worktrees received a same-size byte edit with the original modification time restored. Git's object hashes independently confirmed both edits.

| First status after the edit | Fresh native worktree | Aged standby |
| --- | --- | --- |
| Default Git settings | Detected | Detected |
| `core.trustctime=false` at status time | Detected | Missed |
| `core.checkStat=minimal` at status time | Detected | Missed |

Apple Git 2.54.0 and Homebrew Git 2.52.0 produced the same result. This control tested the index behavior on one file. It did not implement or time a standby pool. Checking configuration only when creating the worktree cannot cover settings changed at status time. The proposal also publishes older file timestamps. [Control and exact results](standby.json) · [Control runner](standby_control.py)

## What to optimize

For repositories that already use Git's built-in file monitor, test reusing Anton's sealed seed as the verified reference, checking clone identity and collecting Git stat data in the existing macOS metadata walk. The previous prototype paid for a separate reference and extra passes. Keep Git's ordinary refresh for a stale token, unsupported files or an inconclusive check. Compare the entire cold-to-ready cycle and repeat RPC plus first status with native T3 on both Macs. Include same-size restored-time edits, changing Git settings, monitor loss, disk traffic and concurrent claims. The [existing monitor experiment](../../t3-cache-metadata/monitor-app/README.md) preserved edit detection and improved checkout plus status on the mini, while costing additional reads and a slower checkout request. A faster compatible path for default Git remains open.

## Reproduce

Use the packaged Apple Silicon T3 binary, public source fixture and Rust writer build described in the [first-read study](../README.md). Use an empty work directory on APFS, with private profiles on the same volume. From the repository root:

```sh
study="$PWD/bench/first-reads"
patch -s -o "$WORK/measured.py" bench/t3_builtin_cache.py < "$study/rpc.patch"
cp bench/results/checkout-macos-rc4-5413/run.py "$WORK/checks.py"
mkdir -p "$WORK/profiles"
export PYTHONPATH="$WORK:$PWD/bench"
python3 "$study/refresh-attribution/measure.py" --scratch "$WORK/profiles" --writer "$WRITER" \
  --t3 "$T3" --fixture-repo "$FIXTURE" --node "$NODE" --output "$WORK/phases.json"
python3 "$study/refresh-attribution/standby_control.py" "$WORK/standby.json" "$WORK/profiles"
```
