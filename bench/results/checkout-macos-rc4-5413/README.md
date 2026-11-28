# Packaged T3 nightly .5413 and Anton RC4 on Apple Silicon

T3 `v0.1.14-nightly.20261128.5413` and Anton `v0.2.0-rc.4` completed 24 authenticated `vcs.createWorktree` requests on a Mac mini with macOS 27.0.1 and APFS. All checkouts had the requested branch, expected HEAD, clean Git status and exact tracked mode and byte manifest for the pinned 6,001-file, 114,354,961-byte public fixture. Editing and restoring one repeated checkout per profile left its source and three siblings clean and unchanged. [Observations](raw.json)

| Route | Creates | Verified cache use |
| --- | ---: | --- |
| Stock T3 | 8 | No cache entries |
| T3 built-in cache | 8 | 2 misses, 6 hits with all 6,001 clone IDs matching the payload per hit |
| Anton RC4, T3 cache off | 8 | 2 misses, 6 seed hits with all 6,001 clone IDs matching the payload per hit |

Two reversed blocks used fresh private profiles, each with one cold request and three same-revision repeats under different branches. Built-in T3 prepared its cache automatically. Anton ran normal `warm` after the cold response and initial Git status. Readiness was observed 31 and 33 ms after the cold response for built-in T3 and 1,076 and 1,266 ms for Anton. These observations include the first external Git status. File-data counts group APFS clone IDs for the tracked paths and cache files. Provider state, the profile database and filesystem metadata are outside those counts. This smoke covers the packaged server RPC on one host.

The T3 archive matched GitHub’s digest and the official SHA256SUMS entry. The Anton archive matched GitHub’s digest and its checksum sidecar. The runner verifies both unpacked binary hashes and versions, the original fixture bundle hash when supplied, the fixture Git tree and the full tracked manifest. [T3 asset digests and tag commit](t3-assets.json) · [Anton RC4 asset digests and tag commit](../package-rc4/assets.json)

| Route | Repeat create, median | First status after repeat, median |
| --- | ---: | ---: |
| Stock T3 | 1,368 ms | 32.7 ms |
| T3 built-in cache | 388 ms | 31.3 ms |
| Anton RC4 | 1,974 ms | 31.7 ms |

Each median covers six requests across two independent profiles. The built-in cache completed every repeat create sooner than RC4. These RPCs include T3’s Git work after creating the checkout. First status is a separate native Git invocation.

![Repeat create time of stock, built-in and Anton on packaged T3](repeat-create.png)

## Reproduce

Use the downloaded Apple Silicon release archives and binaries, the pinned fixture checked out on `main` and a disposable APFS directory. The earlier runner supplied the RPC and clone checks. The source delta updates the two release pins, drops mtime sampling and adds the edit-and-restore control. [Runner](run.py) · [Source delta](runner.patch) · [Fixture builder](../checkout-macos-rc2/harness/build_t3_fixture.py)

```sh
python3 bench/results/checkout-macos-rc4-5413/run.py \
  --t3 "$T3_BINARY" --t3-archive "$T3_ARCHIVE" \
  --anton "$ANTON_BINARY" --anton-archive "$ANTON_ARCHIVE" \
  --fixture "$FIXTURE_REPO" --fixture-bundle "$ORIGINAL_BUNDLE" \
  --scratch "$PRIVATE_APFS_SCRATCH" \
  --node /opt/homebrew/bin/node --path /opt/homebrew/bin:/usr/bin:/bin \
  --output "$OUTPUT"
```

Omit `--fixture-bundle` for a regenerated fixture. The same tree and tracked manifest are required.
