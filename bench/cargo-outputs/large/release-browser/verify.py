"""Recompute the click and sharing summaries from the raw holdout."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "browser"))
from summarize import edited_block_mappings


def verify(result):
    assert result["state"] == "complete"
    assert Counter(tuple(block["order"]) for block in result["blocks"]) == {
        ("stock", "candidate"): 2, ("candidate", "stock"): 2
    }
    summary = []
    count = result["clicks_per_arm"]
    for block in result["blocks"]:
        assert len(block["cold"]) == 4
        assert len(block["warm"]) == 2 * count
        assert len(block["clicks"]) == len(block["warm"])
        assert all(row["href"] == f"/fixture-{row['thread']}" for row in block["warm"])
        assert [row["ms"] for row in block["warm"]] == [row["ms"] for row in block["clicks"]]
        first, second = edited_block_mappings({
            "post_fiemap": block["after_fiemap"], "edit_checks": block["writes"]
        })
        assert first == second and first[1]
        assert block["writes"]["both_write_directions"] == "passed"
        assert "shared" not in block["before_fiemap"] and "encoded" not in block["after_fiemap"]
        assert block["checksums"]["status"] == ["", ""]
        attempts = block["attempts"]
        accepted = [
            call for attempt in attempts for call in attempt["calls"]
            if call["return"] == call["status"] == 0 and call["accepted"]
        ]
        assert sum(call["accepted"] for call in accepted) == block["bytes"]
        assert sum(row["size"] for row in block["checksums"]["files"]) == block["bytes"]
        assert all(len(set(row["inodes"])) == 2 for row in block["checksums"]["files"])

        arms = {}
        for arm in block["order"]:
            clicks = [row for row in block["clicks"] if row["arm"] == arm]
            values = sorted(row["ms"] for row in clicks)
            assert len(values) == count
            process_overlaps = kernel_overlaps = 0
            for click in clicks:
                lo, hi = click["inner_click_window"]
                process = any(max(lo, attempt["start_ns"]) < min(hi, attempt["end_ns"]) for attempt in attempts)
                kernel = sum(lo < call["start_ns"] <= call["end_ns"] < hi for call in accepted)
                assert process == click["maintenance_overlap"]
                assert kernel == click["kernel_calls_wholly_inside"]
                process_overlaps += process
                kernel_overlaps += bool(kernel)
            arms[arm] = {"median_ms": median(values), "p95_ms": values[math.ceil(.95 * count) - 1],
                         "process_overlap_clicks": process_overlaps, "kernel_overlap_clicks": kernel_overlaps}
            assert arms[arm] == block["arms"][arm]
        assert not arms["stock"]["process_overlap_clicks"]
        summary.append({"block": block["block"], "order": block["order"], "arms": arms,
                        "accepted_bytes": block["bytes"], "accepted_kernel_calls": len(accepted)})
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.input.read_text())), indent=2))
