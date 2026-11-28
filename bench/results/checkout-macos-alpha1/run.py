#!/usr/bin/env python3
"""Run two reversed packaged-T3/Anton RPC pairs in private profiles."""
import argparse
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "harness"))
spec = importlib.util.spec_from_file_location(
    "t3_builtin_cache", HERE / "harness" / "t3_builtin_cache.py"
)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser()
    for name in ("t3", "anton", "scratch", "fixture", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--node", required=True)
    p.add_argument("--path", required=True)
    p.add_argument("--anton-head", required=True)
    p.add_argument("--fixture-bundle-sha256", required=True)
    a = p.parse_args()
    a.t3 = a.t3.resolve(strict=True)
    a.rust = a.anton.resolve(strict=True)
    a.scratch = a.scratch.resolve(strict=True)
    a.fixture_repo = a.fixture.resolve(strict=True)
    a.path = str(a.path)
    a.node = str(a.node)
    a.mixed = False
    a.messages = 80
    a.rounds = 1
    # Six requests after the first miss. Each arm gets two fresh profiles per
    # reversed pair. Browser timing is outside this checkout-focused run.
    old_trial = bench.trial

    os.environ["ANTON_QUALIFY_REPEATS"] = "7"
    os.environ["ANTON_SKIP_BROWSER"] = "1"
    result = {
        "status": "RUNNING",
        "purpose": "latest packaged T3 versus Anton preview, repeated exact hits",
        "host": "Apple Silicon MacBook Pro",
        "platform": platform.platform(),
        "source_fixture": "private extracted Git bundle checkout; 6,001 tracked files",
        "source_fixture_bundle_sha256": a.fixture_bundle_sha256,
        "source_fixture_tree": bench.output(
            "/usr/bin/git", "-C", a.fixture_repo, "rev-parse", "HEAD^{tree}"
        ),
        "source_fixture_manifest_sha256": hashlib.sha256(
            bench.manifest(a.fixture_repo).encode()
        ).hexdigest(),
        "t3_archive_sha256": "a57423b6c711648fa0abb3f2defd599e403d8e64e4c97e0143d07b4e910a333c",
        "t3_binary_sha256": sha(a.t3),
        "t3_version": bench.output(a.t3, "--version"),
        "anton_head": a.anton_head,
        "anton_binary_sha256": sha(a.rust),
        "anton_version": bench.output(a.rust, "--version"),
        "git": bench.output("/usr/bin/git", "--version"),
        "node": bench.output(a.node, "--version"),
        "orders": [["builtin", "anton"], ["anton", "builtin"]],
        "trials": [],
    }
    def save():
        tmp = a.output.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, indent=2) + "\n")
        tmp.replace(a.output)
    save()
    for block, order in enumerate(result["orders"], 1):
        for position, arm in enumerate(order, 1):
            with tempfile.TemporaryDirectory(prefix=f"pair{block}-{arm}-", dir=a.scratch) as d:
                root = Path(d)
                row = old_trial(a, root, arm, None)
                row["profile"] = "fresh isolated profile"
                row.update(block=block, position=position)
                result["trials"].append(row)
                save()
                print(block, arm, "creates", len(row["creates"]), flush=True)
    result["status"] = "COMPLETE"
    save()


if __name__ == "__main__":
    main()
