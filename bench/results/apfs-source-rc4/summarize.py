#!/usr/bin/env python3
"""Confirm the completed matched 40-checkout evidence and summarize bytes."""
import hashlib
import json
from pathlib import Path


def main():
    directory = Path(__file__).resolve().parent
    inputs = ("apple-stock-forty", "apple-builtin-forty", "apple-exact-forty", "apple-candidate-forty")
    rows, digests, identities = {}, {}, set()
    for name in inputs:
        payload = (directory / (name + ".json")).read_bytes()
        result = json.loads(payload)
        assert result["status"] == "COMPLETE"
        assert result["external_home"] and result["volume_primary_group"]
        assert result["intended_checkouts"] == 40
        key = name.split("-")[1]
        digests[key] = hashlib.sha256(payload).hexdigest()
        arm, = result["arms"]
        identities.add((result["macos"], result["git"], result["node"], result["sha256"]["t3"],
                        result["fixture_head"], result["fixture_tree"], result["anton_base_commit"],
                        arm["source"]["manifest"], arm["source"]["permission_manifest"]))
        assert arm["status"] == "COMPLETE" and len(arm["requests"]) == 40
        assert arm["volume_root_owner_group"] == arm["source_root_owner_group"] == arm["normal_uid_gid"]
        assert arm["post_measure_edit"]["restored_clean"]
        assert arm["post_measure_edit"]["peer_source_and_cache_unchanged"]
        assert arm["post_measure_edit"]["was_source_shared"] == (key == "candidate")
        assert all(r["manifest"] == arm["source"]["manifest"] and r["head"] == result["fixture_head"]
                   and r["permission_manifest"] == arm["source"]["permission_manifest"]
                   and r["git_index"]["entries"] == 6001 and not r["status"]
                   and r["anton_seed_hits"] == int(key in ("exact", "candidate"))
                   and r["payload_clone_matches"] == (6001 if key != "stock" else 0)
                   and r["source_clone_matches"] == (3343 if key == "candidate" else 0)
                   for r in arm["requests"])
        rows[key] = {
            "above_empty_bytes": arm["total_above_empty_bytes"],
            "net_priming_bytes": arm["net_priming_bytes"],
            "checkout_growth_bytes": arm["growth_after_priming_bytes"],
            "confirmed_cache_hits": sum(r["observed_cache_hit"] for r in arm["requests"]),
            "seed_worktree_clone_matches": sum(r["payload_clone_matches"] for r in arm["requests"]),
            "source_worktree_clone_matches": sum(r["source_clone_matches"] for r in arm["requests"]),
            "source_seed_share": arm.get("source_to_seed"),
            "explicit_warm": arm.get("explicit_warm"),
            "priming": arm["priming"],
        }
    assert len(identities) == 1
    stock, builtin, exact, candidate = (rows[key]["above_empty_bytes"] for key in ("stock", "builtin", "exact", "candidate"))
    print(json.dumps({"raw_sha256": digests, "arms": rows,
                      "stock_to_candidate": stock / candidate,
                      "stock_to_exact": stock / exact,
                      "stock_to_builtin": stock / builtin,
                      "candidate_above_empty_saving_over_builtin_bytes": builtin - candidate,
                      "candidate_above_empty_saving_over_exact_bytes": exact - candidate},
                     indent=2))


if __name__ == "__main__":
    main()
