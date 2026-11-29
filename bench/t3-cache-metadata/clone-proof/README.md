# APFS clone verification for T3

A writable clone and a sealed APFS witness let a private checkout verify 6,001 regular files without rereading 114,354,961 bytes. On a Mac16,5 running macOS 27.2.1, the four native-donor clones passed all 6,001 file checks. The benchmark used public fixture commit `81adb3dd7b0da1d9ccdd0f2fadd6af308a50c974` and 400 directories including the root.

| Repeat checkout operation | Median | Range |
| --- | ---: | ---: |
| Clone writable donor and run witness proof | 68.070 ms | 57.444–79.529 ms |
| Clone sealed witness, clear inherited immutable flags, and run proof | 234.800 ms | 228.254–296.493 ms |
| Witness proof internal scan on writable clones | 25.530 ms | 24.215–27.047 ms |
| Full native Git-blob SHA-1 verification on the same writable clones | 615.854 ms | 589.018–626.989 ms |

The repeat-path rows include CLI process time. The direct-witness row sums clone, unseal, and proof times. Half its trials ran the SHA oracle before proof. The writable-donor arm measured clone and proof consecutively before SHA. The four arms alternated first position. One-time preparation took 35.855 ms to clone the witness, 154.786 ms to seal it recursively, and 704.837 ms to certify it against the Git tree, including SHA process startup. The raw [results.json](results.json) records checkout preparation, trial order, internal scan times, process wall times, and controls.

## Preconditions and use

Create the private native donor from the target checkout. Clone the witness on the same APFS volume, mark its files and directories immutable, then verify its bytes, regular-file types, and Git executable bits against the exact intended Git tree. This runner uses raw Git blobs. Git checkouts with filters, line-ending conversions, symlinks, gitlinks, or index changes need their existing verification path unless the caller has independently qualified those entries.

Keep the witness live and under the cache lease from certification through proof. The caller keeps the destination private and stable until verification and publication. The CLI checks source immutability but trusts the caller to bind that source and the supplied paths to the intended Git tree. The proof is a series of directory observations, with no atomic filesystem snapshot across the scan.

```sh
rustc --edition=2021 -O proof.rs -o proof
./proof ABS_WITNESS_ROOT ABS_PRIVATE_DEST NUL_TERMINATED_PATHSLIST

python3 run.py /absolute/path/to/public-fixture
```

The proof checks the active device and APFS volume UUID for both roots. It reads exact directory names, live device, type, mode, data generation, data length, and clone ID using `getattrlistbulk`. It requires a nonzero source generation and clone ID, and generation one in the destination. It declines incomplete records, unrecognized generations, empty data forks, mismatched paths, and unsealed source files. Git's executable bit comes from the owner execute bit. An exit status of 1 reports unproved paths, and 2 indicates a CLI or input-read error. Only exit status zero means all listed paths qualified. The helper leaves byte fallback to the caller.

## Controls

The full-tree scan declined ordinary writes, in-place same-size writes with the exact original mtime restored, changed and byte-identical replacements, executable chmod, symlinks, and a case alias on the case-insensitive volume. It declined writable mmap at every sampled phase, including before a byte changed, while the independent oracle verified when bytes had changed. Removing the clone ID request left all 6,001 paths unproved. A fresh clone of unrelated same-size data failed the clone-ID check. An intentionally unsealed witness file declined.

Editing the writable donor in place and cloning it again declined exactly the changed path. The witness still passed all 6,001 Git-blob checks. A direct clone of the immutable witness inherited the immutable flags in SDK flag controls. The last writable-donor trial confirmed that every cloned file and directory lacked those flags.

This standalone experiment covers one MacBook, one APFS build, and one fixture. It does not measure T3 publication, Git FSMN correctness, remount behavior, or the proof under concurrent destination writes. The earlier per-descriptor study documents the cross-volume device-reuse control. [Volume-bound APFS proof](../../apfs-generation-refresh/README.md)
