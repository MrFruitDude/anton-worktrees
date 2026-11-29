"""Measure the two-hop encoder and verify every source hash and sampled range."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import time


def run(argv):
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = subprocess.run(argv, text=True, capture_output=True, check=True)
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(result=json.loads(result.stdout), wall_s=time.monotonic() - start,
                cpu_s=usage.ru_utime + usage.ru_stime - before.ru_utime - before.ru_stime,
                cumulative_max_rss=usage.ru_maxrss)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("tool", "inventory", "archive", "result"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    if args.archive.exists() or args.result.exists():
        parser.error("new archive and result paths required")
    output = {"state": "RUNNING"}
    output["pack"] = run([args.tool, "pack", args.inventory, args.archive, "gear", "4096", "12", "114688", "true"])
    with args.archive.open("rb") as f:
        output["archive_sha256"] = hashlib.file_digest(f, "sha256").hexdigest()
    args.result.write_text(json.dumps(output, indent=2) + "\n")
    output["verify"] = run([args.tool, "verify", args.archive, args.inventory])
    assert output["verify"]["result"]["files_verified"] == output["pack"]["result"]["files"]
    assert output["verify"]["result"]["reads_verified"] == 1024
    output["state"] = "COMPLETE"
    args.result.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
