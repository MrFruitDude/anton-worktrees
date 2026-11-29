"""Print median four-worktree completion times, unique payload and attributed disk traffic."""

import json
from pathlib import Path
from statistics import median as med

HERE = Path(__file__).resolve().parent


def complete(name):
    value = json.loads((HERE / name).read_text())
    assert value["status"] == "COMPLETE"
    return value


def native(filename):
    out = {}
    records = complete(filename)["trials"]
    for arm in ("stock", "exclusive", "shared"):
        g = [r for r in records if r["arm"] == arm]
        assert len(g) == 6
        out[arm] = dict(
            hits=sum(r["seed_hits"] for r in g),
            create_ms=med(r["wall_ms"] for r in g),
            with_status_ms=med(r["wall_ms"] + r["first_status"]["wall_ms"] for r in g),
            with_status_cpu_ms=med(
                r["child_cpu_ms"] + r["first_status"]["child_cpu_ms"] for r in g
            ),
            new_payload_mib=med(r["additional_payload"] for r in g) / 2**20,
        )
    return out


def device(filename):
    g = complete(filename)["runs"]
    out = {}
    for arm in sorted({r["arm"] for r in g}):
        trials = [r for r in g if r["arm"] == arm]
        values = []
        for r in trials:
            stages = [r[k] for k in ("prep", "create", "first_status")]
            stages.extend(x["device"] for x in r.get("user_reads", []))
            value = {
                k: sum(t[k] for t in stages) / (2**20 if k.endswith("bytes") else 1)
                for k in ("read_bytes", "write_bytes", "read_ops", "write_ops")
            }
            value["status_read_mib"] = r["first_status"]["read_bytes"] / 2**20
            value["create_status_ms"] = (
                r["create_process"]["wall_ms"] + r["status_process"]["wall_ms"]
            )
            value["create_status_cpu_ms"] = (
                r["create_process"]["child_cpu_ms"]
                + r["status_process"]["child_cpu_ms"]
            )
            if r.get("user_reads"):
                value["one_file_ms"], value["all_files_ms"] = [
                    item["ms"] for item in r["user_reads"]
                ]
            assert r["verified"] == 4 and r["positive_control"]["read_bytes"] >= 1048576
            values.append(value)
        out[arm] = {k: med(v[k] for v in values) for k in values[0]}
    return out


def t3(filename):
    rows = complete(filename)["runs"]
    out = {}
    for arm in sorted({r["arm"] for r in rows}):
        profiles = [r for r in rows if r["arm"] == arm]
        assert len(profiles) == 2 and all(r["checked"] == 8 for r in profiles)
        out[arm] = [
            dict(
                hits=sum(r["waves"][wave]["seed_hits"] for r in profiles),
                ms=[round(r["waves"][wave]["wall_ms"]) for r in profiles],
                new_mib=[
                    r["waves"][wave]["added_payload_bytes"] / 2**20 for r in profiles
                ],
            )
            for wave in range(2)
        ]
    return out


if __name__ == "__main__":
    for host in ("mac", "linux"):
        for size in ("small", "large"):
            name = f"{host}-{size}.json"
            print(name, json.dumps(native(name), indent=2))
        name = f"device-{host}.json"
        print(name, json.dumps(device(name), indent=2))
    for name in ("linux-t3.json", "linux-t3-parent.json"):
        print(name, json.dumps(t3(name), indent=2))
    print("combined-apfs.json", json.dumps(device("combined-apfs.json"), indent=2))
