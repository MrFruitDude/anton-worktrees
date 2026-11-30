# Full-source Linux T3 thread opens

24 of 72 planned warm thread opens produced a verified destination and visible final message. 4 profiles ended before warm clicks could be recorded. Neither candidate profile produced a warm timing. The experiment leaves the candidate’s thread latency unqualified. [Raw observations](results.json)

| Block | Route | Checkouts with saved integrity proof | Verified warm opens | Median click to visible message |
| --- | --- | ---: | ---: | ---: |
| 1 | Stock Git | 4 | 12 / 12 | 231 ms |
| 1 | Released RC7 | 4 | 12 / 12 | 163 ms |
| 1 | RC7 with concurrent reads | 0 | 0 / 12 | Unavailable |
| 2 | RC7 with concurrent reads | 4 | 0 / 12 | Unavailable |
| 2 | Released RC7 | 0 | 0 / 12 | Unavailable |
| 2 | Stock Git | 0 | 0 / 12 | Unavailable |

Each profile used packaged Linux T3 .5465, the public 6,001-file checkout and four synthetic threads with 80 messages each. The first visit per thread was a warm-up. The browser timed each subsequent sidebar click until the destination URL and visible final message matched. The second block reversed both route and thread order. Browser timing started after checkout, content and edit-isolation verification. It excludes service startup and pairing.

In block 1 the candidate first timed out navigating to the pairing page. A retry timed out restarting the private T3 service. A third attempt timed out starting its checkout server. Block 2 verified all four candidate worktrees, including three seed hits and three helper receipts. The browser then opened a blank page and timed out waiting for the sidebar. The released RC7 and stock Git profiles also timed out starting their checkout servers in block 2. These are startup failures. Assigning them a click latency or attributing them to the read workers would require additional evidence.

Host load varied during the trials. Startup allowances were extended during recovery. A preliminary ChromeDriver run also timed out while closing a session. Its samples are excluded from this CDP matrix. Per-profile failures and missing timings remain in the data.

Run the parent T3 harness with its pinned executables and bundle, a private Btrfs scratch directory, a fresh output path and the additional flag `--browser`. The trial requires Chromium and Node on Linux. `--resume` verifies input identities and continues an interrupted matrix. [Runner](../run.py) · [Browser setup](../browser_trial.py)
