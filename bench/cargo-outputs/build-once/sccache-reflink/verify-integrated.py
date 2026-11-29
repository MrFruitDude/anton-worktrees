"""Read back the native wrapper evidence and summarize matched warm phases."""
import json
from pathlib import Path
from statistics import median
import sys

EXPECTED = ["populate"] + ["clone"] * 4 + ["fallback", "populate", "clone"] * 3 + ["clone"]


def summary(evidence):
    assert evidence["state"] == "complete"
    assert [(row["pair"], row["enabled"]) for row in evidence["runs"]] == [
        (1, False), (1, True), (2, True), (2, False)
    ]
    site = evidence["siteprobe"]
    assert site["no_sidecar_operations"]
    assert len(site["checkouts"]) == 2
    assert all(row["passed"] and row["reported"] == row["expected_cargo_out_dir"]
               for row in site["checkouts"])
    assert site["checkouts"][-1]["stats"]["cache_hits"]["counts"] == {}
    assert site["checkouts"][-1]["stats"]["cache_misses"]["counts"] == {"Rust": 2}
    rows = []
    for arm in evidence["runs"]:
        assert arm["private_write_isolation"]
        assert arm["stats"]["cache_hits"]["counts"] == {"Rust": 8}
        assert arm["stats"]["cache_misses"]["counts"] == {"Rust": 1}
        assert not arm["stats"]["compile_fails"]
        assert arm["events"] == (EXPECTED if arm["enabled"] else [])
        assert arm["fallback_controls"] == (
            ["missing donor", "unsealed replacement", "valid in-place same-length archive mode change"]
            if arm["enabled"] else []
        )
        assert arm["public_controls"] == ["pre-existing public output replaced", "first public hit output edited"]
        mutation = arm["archive_mutation"]
        assert mutation["same_inode"] and mutation["same_length"] and mutation["valid_zip"]
        assert mutation["old_sha256"] != mutation["new_sha256"]
        assert mutation["old_mode"] != mutation["new_mode"]
        phases = arm["phases"]
        assert [phase["name"] for phase in phases] == ["a", "b"] + [f"repeat-{i}" for i in range(7)]
        for prefix in ("", "metadata_"):
            assert len({phase[prefix + "sha"] for phase in phases}) == 1
            assert len({phase[prefix + "inode"] for phase in phases}) == len(phases)
        assert [phase["mode"] for phase in phases[:7]] == [mutation["old_mode"]] * 7
        assert [phase["mode"] for phase in phases[7:]] == [mutation["new_mode"]] * 2
        warm = [phase["ms"] for phase in phases[2:5]]
        rows.append({"pair": arm["pair"], "patch_enabled": arm["enabled"],
                     "cold_compile_ms": phases[0]["ms"], "first_hit_ms": phases[1]["ms"],
                     "warm_ms": warm, "warm_median_ms": median(warm),
                     "first_hit_plus_three_warm_ms": round(phases[1]["ms"] + sum(warm), 2),
                     "sidecar_logical_bytes": arm["retained_logical_bytes"]})
    return {"wrapper_trials": rows, "siteprobe": "private OUT_DIRs, two misses, no sidecar operations"}


if __name__ == "__main__":
    print(json.dumps(summary(json.loads(Path(sys.argv[1]).read_text())), indent=2))
