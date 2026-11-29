"""Read back the paired mounted cache comparison."""
import json
from pathlib import Path

r = json.loads(Path("results.json").read_text())
native = json.loads(Path("native-warm.json").read_text())
assert r["state"] == "complete"
assert native["fixture"] == r["fixture"]
for variant in ("reuse_direct", "disjoint_direct", "reuse_buffered"):
    arms = [row for row in r["runs"] if row["variant"] == variant]
    assert [(a["block"], a["cache_mib"]) for a in arms] == [(1, 0), (1, 16), (2, 16), (2, 0)]
    for arm in arms:
        enabled = arm["cache_mib"] != 0
        first = arm["passes"][0]
        counters = first["counters"]
        assert not counters["decode_errors"]
        assert counters["cache_payload"] <= counters["cache_charge"] <= counters["peak_charge"] <= arm["cache_mib"] * (1 << 20)
        assert first["bytes_verified"] == (75974404 if variant.startswith("reuse") else 22027220)
        if variant.startswith("reuse"):
            assert counters["decoder_calls"] == (936 if enabled else 15026)
            assert counters["donor_hits"] == (358 if enabled else 0)
        else:
            assert not counters["block_hits"] and counters["decoder_calls"] == 2714
            assert bool(counters["evictions"]) == enabled
        if variant == "reuse_buffered":
            assert arm["passes"][1]["counters"]["reads"] == 0
            assert arm["passes"][1]["bytes_verified"] == first["bytes_verified"]
print("Two reversed pairs, decoder and donor counts, capacity, byte verification, and native baselines checked.")
