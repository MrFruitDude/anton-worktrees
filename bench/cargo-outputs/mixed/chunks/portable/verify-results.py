"""Verify the portable run against the original and both native small fixtures."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def record(name):
    return json.loads((ROOT / name).read_text())

original, = [row for row in record("../delta/results.json")["runs"]
             if row["case"] == "gear4-12-dict-delta"]
complete = record("linux-results.json")
assert complete["state"] == "COMPLETE"
latest, = complete["runs"]
assert latest["archive_sha256"] == original["archive_sha256"]
fields = ("bytes", "dictionary_sha256", "logical", "level", "delta_chunks", "unique_chunks", "unique_recipes")
for field in fields:
    assert latest["pack"][field] == original["pack"][field], field
assert latest["pack"]["reused_file_recipes"] == 1065
assert latest["verify"]["files_verified"] == 1480 and latest["verify"]["reads_verified"] == 1024

linux = record("linux-smoke.json")
mac = record("mac-results.json")
for platform, evidence in (("linux", linux), ("mac", mac)):
    assert evidence["state"] == "complete" and evidence["source_preserved"] and evidence["clean_git_status"]
    assert all(case["exit"] for case in evidence["controls"].values())
    assert evidence["corrupt_payload_rejected"]["exit"]
    assert record(platform + "-bounds.json")["status"] == "pass"
    for mode in evidence["modes"]:
        assert mode["verify"]["files_verified"] == 11 and mode["verify"]["reads_verified"] == 1024
        assert mode["pack"]["delta_chunks"] > 0 and mode["pack"]["reused_file_recipes"] == 6
        assert mode["noclobber"]["exit"] and len(mode["direct_reads"]) == 3
        assert (mode["verify"]["packed_advised_cold_read"] is None) == (platform == "mac")
assert [(r["mode"], r["archive_sha256"]) for r in linux["modes"]] == [
    (r["mode"], r["archive_sha256"]) for r in mac["modes"]
]
hashes = [row.split()[0] for row in (ROOT / "linux-source.sha256").read_text().splitlines()][:3]
assert hashes == [row.split()[0] for row in (ROOT / "mac-source.sha256").read_text().splitlines()][:3]
print("Full reference digest and sizes match; both native fixtures and cross-platform digests pass.")
