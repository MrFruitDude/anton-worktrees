"""Check the sccache hit counters and compute the pair totals."""
from pathlib import Path
import json
import sys


def rust_count(report, key):
    return report["stats"][key]["counts"].get("Rust", 0)


def summarize(results):
    assert results["state"] == "complete"
    assert len(results["runs"]) == 6
    assert [[row["policy"] for row in results["runs"] if row["block"] == block]
            for block in (1, 2)] == results["orders"]
    summary = []
    for row in results["runs"]:
        checks = row["checks"]
        assert checks["initial_values"] == ["11 1", "11 1"]
        assert checks["after_concurrent_edits"] == checks["after_b_recheck"] == ["12 1", "13 1"]
        assert checks["b_runs_after_a_clean"] == checks["b_after_rebuild"] == "13 1"
        assert all(row["b_after_clean"]["fresh"].values())
        assert checks["initial_executable_inodes_distinct"] and checks["library_inodes_distinct"]
        output = {"block": row["block"], "policy": row["policy"], "first_build_ms": row["a"]["wall_ms"],
                  "second_build_ms": row["b"]["wall_ms"]}
        total = sum(row[checkout]["wall_ms"] for checkout in ("a", "b"))
        if row["policy"] == "seed":
            assert checks["seed_and_checkout_library_hash_match"] and checks["seed_and_checkout_library_inodes_distinct"]
            output["prep_ms"] = row["prep"]["wall_ms"]
            output["second_clone_ms"] = row["clone"]["b"]["wall_ms"]
            total += output["prep_ms"] + sum(row["clone"][checkout]["wall_ms"] for checkout in ("a", "b"))
        elif row["policy"] == "sccache":
            initial = row["sccache"]["initial_stats"]
            cold = row["a"]["sccache_stats_after"]
            warm = row["b"]["sccache_stats_after"]
            assert initial["cache_location"].startswith("Local disk: ")
            assert not initial["basedirs"] and not initial["stats"]["compile_requests"]
            assert [rust_count(stats, "cache_hits") for stats in (initial, cold, warm)] == [0, 0, 1]
            assert [rust_count(stats, "cache_misses") for stats in (initial, cold, warm)] == [0, 1, 1]
            assert cold["stats"]["cache_writes"] == warm["stats"]["cache_writes"] == 1
            assert all(not stats["stats"]["compile_fails"] for stats in (cold, warm))
            output["warm_rust_hits"] = 1
            output["cold_daemon"] = row["a"]["daemon"]
            output["warm_daemon"] = row["b"]["daemon"]
        output["measured_total_ms"] = round(total, 2)
        summary.append(output)
    return summary


if __name__ == "__main__":
    print(json.dumps(summarize(json.loads(Path(sys.argv[1]).read_text())), indent=2))
