"""Read the completed raw Cargo browser observations and check the counts."""
import argparse
import json
from pathlib import Path
import re
from statistics import median


def edited_block_mappings(fixture):
    """Find the physical address for the 1 MiB write's logical block."""
    maps = []
    size = logical = None
    selected = fixture["edit_checks"]["path"]
    for line in fixture["post_fiemap"].splitlines():
        file_header = re.match(r"^File size of (.*?) is \d+ .* of (\d+) bytes\)", line)
        if file_header:
            size = int(file_header[2])
            logical = (1 << 20) // size if file_header[1].endswith("/" + selected) else None
            continue
        extent = re.match(r"^\s*\d+:\s*(\d+)\.\.\s*(\d+):\s*(\d+)\.\.", line)
        if logical is not None and extent:
            start, end, physical = map(int, extent.groups())
            if start <= logical <= end:
                maps.append((physical + logical - start, "shared" in line))
    assert len(maps) == 2, (selected, maps)
    return maps



def summarize(result):
    assert result["state"] in {"complete", "no-overlap"}
    summary = []
    for block in result["blocks"]:
        arms = {}
        for arm in ("control", "candidate"):
            clicks = [row for row in block["clicks"] if row["arm"] == arm]
            workers = [row for row in block["workers"] if row["arm"] == arm]
            assert len(clicks) == len(workers) == result["clicks_per_arm"]
            accepted = qualified = full = 0
            for click, worker in zip(clicks, workers):
                lower, upper = click["click_window_ns"]
                calls = [call for call in worker["calls"] if call["return"] == call["status"] == 0]
                accepted += sum(call["accepted_bytes"] for call in calls)
                overlaps = [call for call in calls if call["accepted_bytes"]
                            and lower < call["start_ns"] <= call["end_ns"] < upper]
                assert len(overlaps) == click["fully_inside_calls"]
                intersections = [call for call in calls if call["accepted_bytes"]
                                 and max(lower, call["start_ns"]) < min(upper, call["end_ns"])]
                assert len(intersections) == click["intersecting_calls"]
                qualified += bool(intersections)
                full += sum(call["accepted_bytes"] == 4 * (1 << 20) for call in overlaps)
            fixture = block["cargo_fixtures"][arm]
            assert accepted == fixture["bytes_accepted"]
            assert fixture["edit_checks"]["both_write_directions"] == "passed"
            assert fixture["edit_checks"]["started_shared"] == (arm == "candidate")
            first, second = edited_block_mappings(fixture)
            if arm == "candidate":
                assert first == second and all(entry[1] for entry in (first, second))
            else:
                assert first[0] != second[0] and not any(entry[1] for entry in (first, second))
            assert len(block["cold"]) == 4 and len(block["warm"]) == 2 * result["clicks_per_arm"]
            durations = [row["ms"] for row in clicks]
            arms[arm] = {"median_ms": median(durations), "max_ms": max(durations),
                         "accepted_bytes": accepted, "qualifying_clicks": qualified,
                         "fully_inside_4mib_calls": full}
        assert arms["candidate"]["qualifying_clicks"] == block["qualified_clicks"]
        assert arms["candidate"]["fully_inside_4mib_calls"] == block["whole_inside_4mib_calls"]
        assert arms["control"]["accepted_bytes"] == arms["control"]["qualifying_clicks"] == 0
        summary.append({"block": block["block"], "order": block["order"],
                        "end_apparent_scratch_bytes": block["apparent_scratch_bytes"], **arms})
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.results.read_text())), indent=2))
