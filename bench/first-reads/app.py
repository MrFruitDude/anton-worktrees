"""Measure cache decisions, first use and browser navigation in the packaged T3 app."""

import argparse
import importlib.util
import json
from pathlib import Path
from urllib.parse import urlparse
import resource
import tempfile

import measured


def main():
    parser = argparse.ArgumentParser()
    for name in ("t3", "scratch", "fixture-repo", "plain", "advice", "writer", "checks", "output", "node"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--chromium")
    parser.add_argument("--chromedriver")
    parser.add_argument("--rounds", type=int, default=16)
    a = parser.parse_args()
    assert bool(a.chromium) == bool(a.chromedriver)
    spec = importlib.util.spec_from_file_location("checks", a.checks)
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    assert measured.sha(a.t3) == checks.SHA256["t3"]
    assert measured.manifest(a.fixture_repo) == checks.FIXTURE_MANIFEST
    a.path = "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    a.messages, a.mixed, a.skip_browser, a.sample_mtime, a.repeats = 80, False, not a.chromium, False, 4
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(1024, soft), hard))
    head = measured.output("git", "-C", a.fixture_repo, "rev-parse", "HEAD")
    variants = ("stock", "builtin", "plain", "advice", "writer")
    output = dict(status="RUNNING", binaries={k: measured.sha(getattr(a, k)) for k in ("t3", *variants[2:])}, profiles=[])
    for block, arms in enumerate((variants, variants[::-1])):
        for a.variant in arms:
            a.rust = getattr(a, a.variant) if a.variant in variants[2:] else a.plain
            route = "anton" if a.variant in variants[2:] else a.variant
            with tempfile.TemporaryDirectory(dir=a.scratch) as tmp:
                root = Path(tmp).resolve()
                row = measured.trial(a, root, route, None)
                checks.validate(row, route, head)
                assert [x["writer_claim"] for x in row["creates"]] == [False, a.variant == "writer", False, False]
                row["edit_control"] = checks.check_edit("/opt/homebrew/bin/git", root, a.path)
                for click in row["cold"] + row["warm"]:
                    route_url = urlparse(click.pop("href"))
                    assert route_url.hostname == "127.0.0.1"
                    click["route"] = route_url.path
                row.update(variant=a.variant, block=block)
            output["profiles"].append(row)
            out = a.output.with_suffix(".tmp")
            out.write_text(json.dumps(output, indent=2) + "\n")
            out.replace(a.output)
            print(block, a.variant, flush=True)
    output["status"] = "COMPLETE"
    a.output.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
