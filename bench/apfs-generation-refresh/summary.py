"""Summarize independent trials without pooling their control groups."""

import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
MIB = 1024 * 1024


def complete(folder, name):
    data = json.loads((HERE / folder / name).read_text())
    if data.get("status") != "COMPLETE":
        raise ValueError(f"incomplete {folder}/{name}")
    return data


def cli(folder):
    out = {}
    for case in complete(folder, "results.json")["runs"]:
        groups = {}
        for arm in ("git", "alpha4", "matched", "proof"):
            rows = [row for row in case["trials"] if row["arm"] == arm]
            assert len(rows) == 8
            groups[arm] = {
                "create_ms": statistics.median(row["create"]["ms"] for row in rows),
                "status_ms": statistics.median(
                    row["first_status"]["ms"] for row in rows
                ),
                "both_ms": statistics.median(
                    row["create"]["ms"] + row["first_status"]["ms"] for row in rows
                ),
                "both_cpu_ms": statistics.median(
                    row["create"]["cpu_ms"] + row["first_status"]["cpu_ms"]
                    for row in rows
                ),
            }
        out[case["case"]] = groups
    return out


def application(folder):
    out = {}
    data = complete(folder, "rpc.json")
    for arm in ("stock", "builtin", "alpha4", "matched", "proof"):
        profiles = [trial for trial in data["trials"] if trial["variant"] == arm]
        assert len(profiles) == 2
        warm = [c["ms"] for p in profiles for c in p["creates"][1:]]
        pair = [statistics.median(c["ms"] for c in p["creates"][1:]) for p in profiles]
        ui = [r["ms"] for p in profiles for r in p["warm"]]
        out[arm] = dict(
            cold_ms=statistics.median(p["creates"][0]["ms"] for p in profiles),
            repeat_ms=statistics.median(warm),
            profile_medians=pair,
        )
        if ui:
            out[arm].update(
                browser_median_ms=statistics.median(ui),
                browser_p95_ms=sorted(ui)[(95 * len(ui) + 99) // 100 - 1],
                browser_samples=len(ui),
            )
    return out


def device(folder):
    data = complete(folder, "device.json")
    out = {}
    for arm in ("git", "alpha4", "matched", "proof"):
        trials = [row for row in data["trials"] if row["arm"] == arm]
        assert len(trials) == 4
        totals = []
        for row in trials:
            prep = row["prep_device"]
            phases = row["phases"]
            assert len(phases) == 4 and row["verified"] == 4
            all_work = [
                r[k]["device"]
                for r in phases
                for k in ("create", "first_status", "read")
                if r[k]
            ]
            values = dict(
                added_mib=(row["final_capacity"] - row["initial_capacity"]) / MIB,
                prep_read_mib=prep["read_bytes"] / MIB,
                status_read_mib=sum(
                    r["first_status"]["device"]["read_bytes"] for r in phases
                )
                / MIB,
                open_one_read_mib=phases[0]["read"]["device"]["read_bytes"] / MIB,
                open_all_read_mib=phases[1]["read"]["device"]["read_bytes"] / MIB,
                open_one_ms=phases[0]["read"]["command"]["ms"],
                open_all_ms=phases[1]["read"]["command"]["ms"],
            )
            for key in ("read_bytes", "write_bytes", "read_ops", "write_ops"):
                total = prep[key] + sum(x[key] for x in all_work)
                values[key] = total / MIB if key.endswith("bytes") else total
            totals.append(values)
        out[arm] = {key: statistics.median(r[key] for r in totals) for key in totals[0]}
    return out


if __name__ == "__main__":
    for label in ("pinned", "original-stream", "volume-bound"):
        print(
            json.dumps(
                {
                    label: dict(
                        cli=cli(label), rpc=application(label), device=device(label)
                    )
                },
                indent=2,
            )
        )
