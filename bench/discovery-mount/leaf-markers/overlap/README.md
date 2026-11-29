# T3 warm clicks during RC5 maintenance

Two reversed pairs used the packaged T3 Linux nightly `0.1.14-nightly.20261129.5452` on Btrfs. The runner verified the downloaded RC5 GNU x86-64 archive and binary, and the T3 archive and executable. Each profile used private T3, Git, Anton, HOME, XDG, and Chromium state. The four first thread opens were outside the overlap comparison. Each profile then made 36 revisits. Every click verified the route and visible transcript. [Runner](run.py) · [Raw observations](results.json)

Each profile had the same separate backlog fixture with four linked checkouts of a tracked 8 MiB repository and 384 ordinary depth-two directories. In the RC5 profiles, the runner watched that root with an empty registry before browser timing. At the start of each four-click wave, an independent thread launched one ordinary RC5 `maintain` process after 18 ms with nice level 15 and idle I/O priority. The watch cursor and worker reports came from private RC5 state. The stock profiles made the same clicks without maintenance. Backlog checksums and clean Git status were checked again after all clicks.

The runner bounds each browser click inside its enclosing ChromeDriver request using the measured in-page duration and a 1 ms guard at each end. It checks the actual RC5 executable through `/proc` and samples the child's liveness every 4 ms. Only the time between confirmed live samples contributes to overlap. A click has active overlap if that interval intersects the conservative click interval and the process advanced the cursor or reported non-idle worker activity. The cursor is read before and after the process. Its change proves that discovery advanced in that invocation. Click classification does not time a specific cursor write.

| RC5 profile | Non-idle worker overlap | Cursor advance with idle worker | Idle overlap | Overlap unproven |
| --- | ---: | ---: | ---: | ---: |
| Block 1 | 12 | 4 | 1 | 19 |
| Block 2 | 7 | 2 | 0 | 27 |

Both RC5 profiles automatically enrolled the backlog repository and advanced the cursor in eight of nine maintenance calls. The 19 clicks with proven non-idle process overlap had at least 4.0 to 81.4 ms of overlap. Each of those invocations also advanced the cursor. Overlap was established for a subset of clicks, so the run makes no latency-change claim. [Click intervals, cursor states, and worker reports](results.json)

```sh
python3 -B bench/discovery-mount/leaf-markers/overlap/run.py \
  --t3 "$EXTRACTED_T3/t3" --t3-archive "$T3_ARCHIVE" \
  --rc5 "$EXTRACTED_RC5/strata-worktrees" --rc5-archive "$RC5_ARCHIVE" \
  --scratch "$PRIVATE_BTRFS_SCRATCH" --output "$OUTPUT"
```
