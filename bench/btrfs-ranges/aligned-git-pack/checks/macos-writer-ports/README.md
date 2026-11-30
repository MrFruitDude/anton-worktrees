# Native macOS writer compatibility

The MacBook used a private APFS directory, existing Rust and Git, and pinned vendored crate dependencies. Both the shared aligned-pack crate and the independent same-offset crate were built with `--offline --locked --release`. The Mac verified the staged source and test file hashes before building. The exact snapshot includes `--pack-readback` and `--clone-layout`. [Source hashes](source-sha256.txt)

The shared writer runs the existing native ordinary and delta-base suites, including strict Git pack indexing, exact blob reconstruction, full fsck and aligned byte receipts. The same staged source also ran those suites on Linux, so the pack hashes can be compared directly. The APFS rejection probe supplies a valid blob and manifest to each Linux-only flag and to the combined bound-map form. It checks the exact diagnostic, zero stdout, no created pack, and unchanged scratch directory entries.

## Results

Apple Silicon MacBook Pro Mac16,5 ran macOS 27.2.1 build 26B131 and Git 2.55.0. Native strict pack indexing and full fsck passed for all 16 ordinary blobs and all 12 original delta-suite targets plus their 11 helper blobs. Both pack SHA-256 values matched Linux built from the identical source snapshot.

| Suite | Pack SHA-256 |
| --- | --- |
| Ordinary | `1cd14db52d58ae457546115e5608ea211b73da67f19f8e983eb1346338b9d828` |
| Delta-base | `30b9c185bfaf370c36249ac50221c7a2ce2f74eb4e623b5a529949aec0b28353` |

`--clone-layout`, `--pack-readback` and their combined bound-map/delta invocation each exited 1 with `Error: --clone-layout and --pack-readback require Linux Btrfs`. Each emitted zero stdout bytes. The output did not exist and the directory listing matched its initial state.

The separate same-offset crate passed native cloning, strict indexing, exact blob decode and full fsck on eight public T3 TypeScript blobs and five positive synthetic cases. All 13 output hashes matched the recorded Linux packs. Its random-header, no-span, wrong-OID, no-clobber and cleanup controls also passed. APFS physical extent retention is outside this compatibility test. The new private remote workspace was removed. [Raw results](results.json) · [Linux-only flag probe](verify.py)
