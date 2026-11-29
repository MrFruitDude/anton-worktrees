#!/usr/bin/env python3
"""Validate and summarize the four matched APFS capacity trials."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
ARM_NAMES = {"candidate": "anton", "exact": "anton", "stock": "stock", "builtin": "builtin"}
MATCHED_KEYS = (
    "platform", "macos", "git", "node", "versions", "t3_commit", "anton_experiment_base",
    "fixture_head", "fixture_tree", "fixture_bundle_sha256", "intended_checkouts",
    "image_limit_bytes", "external_home", "preparation",
)


def summarize(results):
    matched = {}
    arms = {}
    for name, route in ARM_NAMES.items():
        raw = (results / f"{name}.json").read_bytes()
        data = json.loads(raw)
        common = {key: data[key] for key in MATCHED_KEYS}
        common.update({key + "_sha256": data["sha256"][key] for key in ("t3", "t3_archive")})
        if not matched:
            matched = common
        assert common == matched, name
        assert data["status"] == "COMPLETE", name
        arm, = data["arms"]
        assert arm["arm"] == route and arm["status"] == "COMPLETE" and arm["scratch_cleaned"], name
        requests = arm["requests"]
        cold, *repeats = requests
        assert [row["index"] for row in requests] == list(range(40)), name
        assert all(row["head"] == matched["fixture_head"] and not row["status"] for row in requests), name
        assert all(all(row[key] == value for key, value in arm["source"].items()) for row in requests), name
        assert not cold["observed_cache_hit"], name
        expected_hits = 39 if name != "stock" else 0
        assert sum(row["observed_cache_hit"] for row in repeats) == expected_hits, name
        assert sum(row["payload_clone_matches"] for row in requests) == 6001 * expected_hits, name
        assert all(row["git_index"]["entries"] == 6001 for row in requests), name
        assert arm["total_above_empty_bytes"] == (
            arm["completed_40_container_bytes"] - arm["empty_container_bytes"]
        ), name
        expected_shares = 3343 if name == "candidate" else 0
        source = arm.get("source_to_seed")
        assert (source["files"] if source else 0) == expected_shares, name
        assert all(row["source_clone_matches"] == expected_shares for row in repeats), name
        assert sum(row["seed_hits"] for row in requests) == (39 if route == "anton" else 0), name
        for key in ("git_detected", "source_and_peer_unchanged", "restored_clean"):
            assert arm["post_measure_edit"][key], (name, key)
        if route != "stock":
            assert arm["post_measure_edit"]["cache_unchanged"], name
        arms[name] = {
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "binary_sha256": data["sha256"]["anton"] if route == "anton" else None,
            "total_above_empty_bytes": arm["total_above_empty_bytes"],
            "initial_source_profile_bytes": arm["initial_source_profile_bytes"],
            "growth_over_source_profile_bytes": arm["increment_over_source_profile_bytes"],
            "cold_rpc_ms": cold["rpc_ms"],
            "repeat_rpc_median_ms": median(row["rpc_ms"] for row in repeats),
            "cold_first_status_ms": cold["first_status_ms"],
            "repeat_first_status_median_ms": median(row["first_status_ms"] for row in repeats),
            "cache_ready_after_first_rpc_ms": arm.get("cache_ready_after_first_rpc_ms"),
            "explicit_warm": arm.get("explicit_warm"),
            "source_to_seed": source,
            "verified_cache_hits": sum(row["observed_cache_hit"] for row in requests),
            "verified_anton_seed_hits": sum(row["seed_hits"] for row in requests),
            "seed_to_tree_clone_matches": sum(row["payload_clone_matches"] for row in requests),
            "source_to_tree_clone_matches": sum(row["source_clone_matches"] for row in requests),
        }
    stock_bytes = arms["stock"]["total_above_empty_bytes"]
    candidate_bytes = arms["candidate"]["total_above_empty_bytes"]
    for arm in arms.values():
        arm["stock_to_arm_capacity_ratio"] = stock_bytes / arm["total_above_empty_bytes"]
    savings = {
        name: {
            "bytes": arm["total_above_empty_bytes"] - candidate_bytes,
            "percent": 100 * (1 - candidate_bytes / arm["total_above_empty_bytes"]),
        }
        for name, arm in arms.items() if name != "candidate"
    }
    concurrent = json.loads((results / "concurrent-edits.json").read_text())
    assert concurrent["git"] == matched["git"] and concurrent["concurrent_writes"] == 2
    for key in ("verified_seed_hit", "first_native_miss", "source_seed_repeat_same_clone_id_before",
                "native_git_detected_both_edits", "first_and_seed_unchanged", "restored_clean"):
        assert concurrent[key], key
    return dict(matched_inputs=matched, matched_arms=arms, candidate_savings=savings, concurrent_edits=concurrent)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=HERE)
    parser.add_argument("--check", action="store_true", help="compare against the saved summary")
    args = parser.parse_args()
    output = json.dumps(summarize(args.results_dir), indent=2) + "\n"
    if args.check:
        assert (args.results_dir / "summary.json").read_text() == output
    else:
        print(output, end="")
