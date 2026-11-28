"""Validate both reversed pairs and print the benchmark tables in Markdown."""

import hashlib
import json
import math
import statistics
from pathlib import Path

MIB = 2**20
root = Path(__file__).resolve().parent
raw = json.loads((root / "raw.json").read_text())
assert raw["status"] == "COMPLETE"
assert (
    raw["runner_sha256"]
    == hashlib.sha256((root / "holdout.py").read_bytes()).hexdigest()
)
assert (
    raw["rpc_runner_sha256"]
    == hashlib.sha256((root / "connection.mjs").read_bytes()).hexdigest()
)
ts = raw["trials"]
assert [(t["pair"], t["arm"]) for t in ts] == [
    (1, "builtin"),
    (1, "page"),
    (2, "page"),
    (2, "builtin"),
]
assert len({t["connection_pid"] for t in ts}) == 4
assert all(t["dirty_checks"] == ts[0]["dirty_checks"] for t in ts)
for t in ts:
    page = t["arm"] == "page"
    assert t["enabled"] != page and t["native_capability"] and t["socket_count"] == 1
    assert (
        len(t["browser_first"]) == 4
        and len(t["browser_warm"]) == 16
        and len(t["creates"]) == len(t["dirty_checks"]) == 12
    )
    assert t["io_control"]["Bytes (Write)"] >= MIB
    assert [r["id"] for r in t["creates"]] == list(map(str, range(4, 16)))
    for k, r in enumerate(t["creates"]):
        assert r["sha"] == raw["refs"][k // 3] and r["first_status_clean"]
        assert (r["shared_unchanged_of_32"] == 32) == ((k % 3 != 0) if page else k != 0)
        assert bool(r["shim_hits"]) == (page and k % 3 != 0)
    if page:
        assert len(t["cache_asset_clone_ids"]) == len(t["prepares"]) == 4
        for k, p in enumerate(t["prepares"]):
            assert p["selected_git"] == {"git": "/usr/bin/git", "ref": f"trial-{k}-0"}
            assert len(p["bundles"]) == k + 1
            if k:
                assert (
                    p["donor"] == raw["refs"][k - 1] and "page_files=2" in p["output"]
                )
    else:
        assert len(t["cache_asset_clone_ids"]) == len(t["prepares"]) == 1


def percentile(v):
    return statistics.median(v), sorted(v)[math.ceil(0.95 * len(v)) - 1]


def print_row(label, values):
    print("| " + " | ".join([label, *values]) + " |")


def timing(label, fn):
    cols = []
    for arm in ("builtin", "page"):
        v = [x for t in ts if t["arm"] == arm for x in fn(t)]
        cols.append(" / ".join(f"{x:.1f}" for x in percentile(v)) if v else "n/a")
    print_row(label, cols)


def timings(t, include, status=False):
    return [
        (r["first_status_ns"][1] - r["first_status_ns"][0]) / 1e6
        if status
        else r["rpc_ms"]
        for r in t["creates"]
        if include(r)
    ]


if __name__ == "__main__":
    print(
        "| RPC or UI, median / nearest-rank p95 in ms | T3 built-in | Page prototype |\n|---|---:|---:|"
    )
    for label, f in [
        (
            "Empty cache, first create (2 per arm)",
            lambda r: r["revision"] == r["repeat"] == 0,
        ),
        (
            "First sight of each sibling (6)",
            lambda r: r["revision"] and not r["repeat"],
        ),
        ("Repeated, verified cache hit (16)", lambda r: r["repeat"] > 0),
        ("All creates (24)", lambda r: True),
    ]:
        timing(label, lambda t, f=f: timings(t, f))
        timing(
            "First clean Git status for these creates",
            lambda t, f=f: timings(t, f, True),
        )
    timing(
        "Browser, first open of each thread (8)",
        lambda t: [r["ms"] for r in t["browser_first"]],
    )
    timing(
        "Browser, repeated opens (32)", lambda t: [r["ms"] for r in t["browser_warm"]]
    )
    print(
        "\n| Totals per private volume | Pair 1 built-in | Pair 1 page | Pair 2 built-in | Pair 2 page |\n|---|---:|---:|---:|---:|"
    )
    ordered = sorted(ts, key=lambda t: (t["pair"], t["arm"]))
    for label, fn in [
        ("Registration, ms", lambda t: t["registration_ms"]),
        (
            "First response to first cache observed, ms",
            lambda t: t["prepares"][0]["from_response_ms"],
        ),
        (
            "Post-status prepare/wait, all revisions, ms",
            lambda t: sum((p["end_ns"] - p["start_ns"]) / 1e6 for p in t["prepares"]),
        ),
        ("Twelve RPCs, s", lambda t: sum(r["rpc_ms"] for r in t["creates"]) / 1000),
        (
            "Median repeated RPC, ms",
            lambda t: statistics.median(timings(t, lambda r: r["repeat"] > 0)),
        ),
        (
            "Registration, 12 creates, first status, branch checks and preparation, s",
            lambda t: t["create_prepare_checks_elapsed_ms"] / 1000,
        ),
        (
            "Separate oracle and dirty checks, s",
            lambda t: t["dirty_verification_ms"] / 1000,
        ),
        (
            "Source over empty volume, MiB",
            lambda t: (t["capacity"]["source"] - t["capacity"]["empty"]) / MIB,
        ),
        *[
            (
                f"{label}, MiB",
                lambda t, k=k: (t["capacity"][k] - t["capacity"]["empty"]) / MIB,
            )
            for k, label in [
                ("after_create", "After 12 creates and caches"),
                ("after_edits", "After staged and unstaged edits"),
                ("after_browser", "After browser"),
            ]
        ],
        (
            "Changed-file physical union, MiB",
            lambda t: sum(t["changed_file_union_bytes"].values()) / MIB,
        ),
        (
            "Image device writes, MiB",
            lambda t: t["create_prepare_status_io"]["Bytes (Write)"] / MIB,
        ),
        (
            "Image device reads, MiB",
            lambda t: t["create_prepare_status_io"]["Bytes (Read)"] / MIB,
        ),
        ("One-minute load at start", lambda t: t["load_start"][0]),
        ("One-minute load after creates", lambda t: t["host_load_end_create"][0]),
    ]:
        vals = [fn(t) for t in ordered]
        print_row(label, ["n/a" if v is None else f"{v:.2f}" for v in vals])
