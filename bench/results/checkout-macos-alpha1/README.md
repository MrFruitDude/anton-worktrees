# macOS 27 packaged checkout comparison

Compared the latest packaged T3 nightly with the Anton `a3d5908` preview on an Apple Silicon MacBook. Both arms used the same 6,001-file public T3 source fixture and fresh profiles. Order was reversed between two blocks. Each profile made one cold request followed by six exact-repeat requests.

| RPC create time | Native T3 cache | Anton preview |
|---|---:|---:|
| Cold miss median (2 profiles) | 1,074 ms | 1,040 ms |
| Confirmed warm hit median (12 requests) | 279 ms | 1,603 ms |
| Warm hit p95 | 322 ms | 1,788 ms |
| First external `git status`, warm requests median | 26.0 ms | 25.6 ms |

Anton’s warm RPC was about 5.8 times slower in this run. The direction was consistent in both reversed blocks. Two cold samples per arm are too few for a firm comparison. The Mac was under background load, so treat all timing as provisional.

The first post-miss `git status` measured 36 and 263 ms for T3, and 27 and 297 ms for Anton. These two-sample results vary with order and load. Warm requests had similar status times, as shown above.

All 28 checkouts passed branch, HEAD, clean-status, and tracked-content manifest checks. Each of the 12 warm hits per arm shared clone identities for all 6,001 tracked files with its cache payload. Anton also recorded six seed hits in each profile. Sampled `st_mtime_ns` matched the cache payload on 48/48 T3 hit samples and 0/48 Anton hit samples; neither arm matched source-file mtimes in these samples. This is a sampled metadata observation, not a claim that the applications promise source-mtime preservation.

## Exact builds

- T3: `v0.1.14-nightly.20261128.5399`, commit `c48413adf9ccba9aace252012155bdc8e99b9e5a`
- T3 macOS arm64 archive SHA-256: `a57423b6c711648fa0abb3f2defd599e403d8e64e4c97e0143d07b4e910a333c` (matched the release `SHA256SUMS` entry)
- T3 extracted executable SHA-256: `c0a7f5fa268a350a65d36f3cba97ed61172cc99181db3ead77aae4c03c958cf8`
- Anton source commit: `a3d59080e504cd199a517067a4365d8399906b05`; native release executable SHA-256: `855b61ac69af1472d20b6594a75404706afb8d7938b511510df2f889c51c0876`
- The fixture bundle SHA-256 was `a3bd98f78ded8f3c8ce1a648db5622ab48879732526ad165d715a3ba07323dc8` and its Git tree was `b9fd7825cf27b09c946322d8f54d52884813154b`. The original raw metadata includes an extra leading digit in the bundle digest. The RC3 run rehashed the same bundle and verified its tracked manifest. [RC3 fixture verification](../checkout-macos-rc3/README.md)

`raw.json` contains all request-level timings, validation digests, cache-sharing counts, and sampled mtimes. The [runner](run.py) uses the [shared T3 harness](../../t3_builtin_cache.py). Timing includes launching a Node client and opening an authenticated connection per request in both arms. No live T3 install, service, or public release was changed.

To reproduce, extract the verified T3 archive, build Anton from the source commit above, materialize the bundle with `git clone --branch main source.bundle source-repo`, then run `python3 run.py` with `--t3`, `--anton`, `--scratch`, `--fixture`, `--output`, `--node`, `--path`, `--anton-head`, and the optional archive paths `--fixture-bundle` and `--t3-archive`. The runner verifies the binary, source tree and tracked Git manifest before timing. The recorded per-checkout manifest is `07b61ab1e8d0661689052d75ece5f79373ac9f37f4990babbfe5f528b2499863`.
