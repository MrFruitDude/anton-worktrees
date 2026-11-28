"""Verify the eight completed volume trials and print the paired metrics."""
import json
import re
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
VARIANTS = ("baseline", "compact", "interned", "window")


def used(row, phase):
    return sum(row["allocation"][phase].values()) - sum(row["allocation"]["empty"].values())


def results(rows):
    schedule = [(0, v) for v in VARIANTS] + [(1, v) for v in reversed(VARIANTS)]
    assert [(r["pair"], r["variant"]) for r in rows] == schedule
    for r in rows:
        assert r["verified"] and r["manifests"] == rows[0]["manifests"] and r["arm"] == "plain"
        assert r["queue"]["rows"] == sum(n for _, n in r["manifests"]) == 78259
        assert len(r["manifests"]) == 13 and r["control"]["read"]["read_bytes"] > 0
        assert all(re.fullmatch("[0-9a-f]{64}", digest) and n > 0 for digest, n in r["manifests"])
        assert r["control"]["write"]["write_bytes"] >= 1 << 20
        assert r["queue"]["version"] == {"baseline": 2, "compact": 3, "interned": 4, "window": 2}[r["variant"]]
    for name in VARIANTS:
        arms = [r for r in rows if r["variant"] == name]
        def pair(extract, pattern):
            return " / ".join(format(extract(r), pattern) for r in arms)
        metrics = [
            pair(lambda r: r["passes"], "d"),
            pair(lambda r: r["queue"]["logical_bytes"] / 1e6, ".2f"),
            pair(lambda r: used(r, "managed") / 1e6, ".2f"),
            pair(lambda r: r["phases"]["maintain"]["io"]["read_bytes"] / 1e6, ".1f"),
            pair(lambda r: r["phases"]["maintain"]["io"]["write_bytes"] / 1e6, ".1f"),
            pair(lambda r: r["phases"]["maintain"]["guest_cpu"], ".1f"),
            pair(lambda r: r["phases"]["maintain"]["wall"], ".1f"),
        ]
        print("| " + " | ".join([name] + metrics) + " |")
    baseline = [r for r in rows if r["variant"] == "baseline"]
    interned = [r for r in rows if r["variant"] == "interned"]
    for key in ("write_bytes", "read_bytes", "write_ops", "read_ops"):
        def average(variant):
            return mean(r["phases"]["maintain"]["io"][key] for r in variant)
        print(key, f"{(average(interned) / average(baseline) - 1) * 100:+.1f}%")


if __name__ == "__main__":
    results(json.loads((HERE / "device.json").read_text())["runs"])
