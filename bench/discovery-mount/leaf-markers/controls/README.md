# Discovery controls

Run as a non-root Linux user on Btrfs with Python 3.11+, Git, and `findmnt`.

```sh
python3 verify.py /path/to/baseline /path/to/candidate > result.json
```

The harness uses independent temporary fixtures on home Btrfs. Pass `--fixture-parent` to choose another Btrfs directory. Use `--recovery-only` to skip the scheduled rescan and run just the four recovery cases.

- **Discovery.** Two roots contain 300 empty leaves each. Each binary enrolled the same 13 repositories, including a cross-root linked worktree, then found one new linked worktree on the scheduled rescan. Both peaked at eight qualifying Git probes per pass. All 44 genuine checkouts stayed clean with unchanged HEADs and payloads. Hidden, skipped, opaque non-UTF-8, over-depth, out-of-scope, symlink, permission and bad-marker cases stayed unenrolled.
- **Cursor recovery.** After one registered and one explicitly excluded repo, each binary recovered from a missing, malformed or truncated cursor. The next `maintain` preserved both registry decisions and enrolled one new repository in each case.
- **Process interruption.** The harness watches a second root and pauses its first qualifying Git probe through a fixture-only Git wrapper. It sends SIGKILL to the maintenance process group, checks that the previous cursor bytes and enrollment decisions survived, then runs `maintain` again. Both binaries enrolled the new repository on that follow-up pass. The kill point precedes discovery writeback.
- **Additional guards.** `guards.json` records equal results using the neighboring [guard harness](../../single-open/guard-parity.py) for Btrfs, group-writable, search-denied, symlink, persisted non-directory, and persisted FIFO fixtures.

`result.json` records qualifying Git probe paths relative to the fixture, stack depths, exact enrollments, and reduced command output for each pass. Timings include Git and maintenance work.

The downloaded RC5 also shared a 256 KiB file while its original descriptor and read-only shared memory mapping were open. A subsequent write through a new hardlink appeared in both immediately. A hardlink created before maintenance also retained its inode and independent edits, and the source checkout stayed clean. [Native mapping result](mapping.json) · [Reproducer](mapping.py)
