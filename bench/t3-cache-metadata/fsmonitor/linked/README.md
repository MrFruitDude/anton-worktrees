# Fsmonitor bootstrap in linked Git worktrees

Two linked worktrees of each private opt-in repository used separate admin
directories and separate Git fsmonitor daemons. The test used Homebrew Git
2.52.0 on the Mac mini's APFS volume and the pinned 6,001-file T3 fixture.
One profile used default Git stat settings. The other used
`core.trustctime=false` and `core.checkstat=minimal`.

Each worktree's native index was located through
`git rev-parse --absolute-git-dir`. The candidate used a token from its own
daemon, a whole-fixture byte and mode proof, and the second-1 backdated native
index. The proof checked all 114,354,961 bytes against their committed Git blob
IDs and verified file type, executable mode and stat stability around each read.
The test compared tracked-status results to an independent Git index without
a monitor. Status measurements exclude untracked enumeration.

## Timing

All four ordinary Git worktree adds started their daemons and persisted an
FSMN v2 token with zero valid entries before first status. The table shows
two worktrees per profile. First status ran with optional index writes disabled
and tracing enabled in both arms.

| Elapsed time | Default stat checks | Relaxed stat checks |
| --- | ---: | ---: |
| Native `git worktree add` | 647–714 ms | 945–955 ms |
| Native first tracked status | 624–785 ms | 63–267 ms |
| Candidate byte and mode proof | 375–388 ms | 433–451 ms |
| Candidate first tracked status | 14–22 ms | 14–24 ms |
| Candidate token, proof, install and first status | 416–438 ms | 485–507 ms |

The candidate timings begin after materialization. Its first status was quick,
while the proof-inclusive subtotal exceeded the native first status in the
relaxed sample. An end-to-end candidate checkout and writable first status
remain unmeasured.

## Isolation and fallback

- The two tokens had different daemon identities. Editing only the first
  worktree after its token and proof invalidated only that path there. The
  sibling remained clean. The edit was same-size and same-second with its exact
  mtime restored. Staging and restoring returned both worktrees to clean status.
- Deliberately installing a sibling's token made Git invalidate the full index.
  The harness restored a local token before further tests.
- Stopping the first daemon left the sibling running. An edit made during the
  capture gap was found through full invalidation after Git automatically
  restarted the stopped daemon. The sibling remained clean.
- Turning off repo-local `core.fsmonitor` after installing the candidate made
  Git detect the edit without monitor path events. Both test profiles restored
  the private setting and stopped every test daemon before removing scratch.

For the same-second cases, the harness reserved an mtime a few seconds ahead
before proof and waited until that wall-clock second to mutate the file. The
wait was part of the test setup and excluded from the clean timing table.

[Raw observations](results.json)

```sh
/usr/bin/python3 linked.py /path/to/pinned-fixture > results.json
```
