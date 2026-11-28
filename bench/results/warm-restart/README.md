# Recover interrupted Git warms

An interrupted background checkout used to lose a queued non-HEAD revision. RC3 keeps a claim until the warm completes. A newer pending revision takes priority on restart. In disposable APFS and Btrfs repositories, both RC3 binaries served the requested revision after restart. Every checkout had the expected commit, bytes and clean Git status. [macOS](mac.json) · [Linux](linux.json)

| Interrupted after Git wrote the test file | APFS | Btrfs |
| --- | ---: | ---: |
| Abandoned file data before recovery | 131,072 B | 131,072 B |
| Abandoned file data after retry | 0 B | 0 B |
| Abandoned file data after an independent `clear-seeds` | 0 B | 0 B |

The worker reclaims its own marked attempt directories under the repository cache lock. Each attempt has a fresh private path. A surviving Git child tried to reopen its old index while a replacement checkout was paused with its file present. The old command failed and the replacement published the correct bytes on both filesystems. Unmarked legacy directories, unrelated paths and outside symlink targets survived. The test covers process termination during checkout. Machine power loss was outside its scope. [Regression and reproduction](../../../tests/warm_restart.py)

In eight Linux pairs, median idle-pass CPU changed from 3.88 to 3.97 ms for one registration and 106.12 to 104.73 ms for 25. Git processes remained at two and 55 respectively. In twelve pairs against the intermediate request-recovery build, median time to warm an already prepared HEAD changed from 13.64 to 14.63 ms on Linux and 19.90 to 20.65 ms on the MacBook. These timings measure background maintenance. [Idle samples](idle.json) · [Idle runner](../../idle_dispatch.py) · [Warm runner](warm_hit.py) · [Linux warm samples](linux-warm-hit.json) · [Mac warm samples](mac-warm-hit.json)
