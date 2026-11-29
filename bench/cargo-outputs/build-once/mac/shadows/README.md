# Writable APFS shadows for disposable Cargo worktrees

macOS 27.0.1 on an Apple M1 mounted one compressed APFS UDZO image twice with separate writable `hdiutil attach -shadow` files. The mounts had distinct devices and the same APFS volume UUID. The test checked the backing path and shadow binding in `hdiutil info -plist`. Each mount kept its own writes through detach and reattach. The base image SHA-256 and its files matched after the experiment.

The fixture used a real offline release build of a zerocopy 0.8.66 app with Cargo 1.93.0 and a small Git repo with Git 2.52.0. Each tree contained a runnable executable and a Rust library. The controls copied or cloned the same payload to two normal APFS directories. All arms used `git worktree add --no-checkout`, same-volume moves into the registered directory, and `git read-tree HEAD` to create the index. This models registering a prematerialized checkout. It does not demonstrate that an unmodified T3 or Git worktree command can manage mount setup or its lifecycle.

All arms ran the executable, hashed an mmap of the executable and library, and passed concurrent independent content and mode edits, Git status and restore, in-volume worktree move, and ordinary removal. The study also verified marker persistence through shadow reattach and absence from the untouched read-only base. Git common metadata stayed outside the mounts and contributed 40,960 allocated bytes across 10 regular files per pair while registered, excluding directories and common repo data.

| Measurement | Ordinary APFS copies | Native APFS clones | Compressed base and two shadows |
| --- | ---: | ---: | ---: |
| Payload prep, two trees or reusable image | 12.0 ms | 7.1 ms | 5.73 s |
| First pair attaches | n/a | n/a | 4.19 s and 139 ms |
| Reattaches | n/a | n/a | 161 ms and 151 ms |
| Payload allocation for two worktrees, or all image files after registration | 30.83 MB | 15.42 MB | 39.00 MB |
| Same storage figure including a source payload donor | 46.25 MB | 15.42 MB | 39.00 MB |

The controls count allocated payload data by distinct APFS clone ID, excluding directory and filesystem metadata. The image count uses host file blocks and includes the compressed base and both shadow files, including metadata they carry. The common Git administration files are separate in every arm. The 4.85 MB base plus shadows occupied 10.16 MB immediately after both attaches and 39.00 MB by the registration, first status and app-run snapshot. The latter grew before edits and stayed allocated after worktree removal. This test does not isolate which action caused the growth.

The first measured shadow library mmap and hash took 14–17 ms, versus about 7 ms on immediate reread. These reads were already touched by verification. The repeat timings are warm, and the first timings did not force a device-cold cache. Native APFS clones were smaller and quicker to prepare for this test. The image workflow is independent of the Rust read-only archive format.

## Reproduction

Use a disposable APFS directory on an Apple Silicon Mac, ordinary Git and a Cargo registry containing zerocopy 0.8.66. Run `python3 study.py --help` for the native path arguments. The runner uses its own image devices and mountpoints. The compiled app, Git metadata, timing and allocation controls are recorded in the raw runs.

[Measured comparison](trial.json) · [First full run](first-trial.json) · [Runner](study.py)
