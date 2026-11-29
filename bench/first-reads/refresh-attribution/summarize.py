"""Summarize matched repeat requests in a traced native T3 and Anton trial."""
import json
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
data = json.loads((HERE / "phases.json").read_text())
assert data["status"] == "COMPLETE" and len(data["profiles"]) == 9
rows = []
for profile in data["profiles"]:
    for request in profile["requests"][1:]:
        r = dict(block=profile["block"], route=profile["variant"], index=request["index"],
                 rpc=request["rpc_ms"], status=request["first_status_ms"])
        if profile["trace"]:
            refresh, = [s for s in request["refresh"] if not s["alternate_index"]]
            assert refresh["exit"] == 0 and refresh["ms"] <= r["rpc"]
            r["scanned"] = int(refresh["counters"]["refresh/sum_scan"])
            r["refresh"] = refresh["ms"]
            r["rest"] = r["rpc"] - r["refresh"]
        rows.append(r)

def select(route, traced, first_only=False):
    return [r for r in rows if r["route"] == route and ("refresh" in r) == traced
            and (r["index"] == 1 or not first_only)]

for variant in ("builtin", "plain", "writer"):
    for traced in (True, False):
        group = select(variant, traced, variant == "writer")
        print(variant, "traced" if traced else "control", "n=", len(group),
              {key:round(median(r[key] for r in group),2)
               for key in ("rpc", "refresh", "rest", "status","scanned") if key in group[0]})
for block in (0, 2):
    group = [r for r in rows if r["block"] == block]
    for index in (1,2,3):
        builtin, = [r for r in group if r["index"] == index and r["route"] == "builtin"]
        plain, = [r for r in group if r["index"] == index and r["route"] == "plain"]
        print("pair", block, index, "RPC gap ms", round(plain["rpc"]-builtin["rpc"],1),
              "refresh gap ms", round(plain["refresh"]-builtin["refresh"],1),
              "share", round((plain["refresh"]-builtin["refresh"])/(plain["rpc"]-builtin["rpc"]),3))
