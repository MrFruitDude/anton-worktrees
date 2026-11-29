"""Compare checking each path with checking shared recipes once in four paired blocks."""
import argparse
import hashlib
import json
from pathlib import Path
import resource
import subprocess
import time


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "release", "control", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    bins = {name: getattr(args, name).resolve(strict=True) for name in ("control", "release")}
    archive_hash = sha(args.archive)
    if archive_hash != "07801e12e399743185cdf9e8e3e46505b8b084776e87b05d023cd601b15e3853":
        parser.error("requires the pinned Cargo archive")
    result = {"archive_sha256": archive_hash, "source": "bef540955544cc91c89d82b1bf145f1bb776ba16",
              "binaries": {name: sha(binary) for name, binary in bins.items()}, "trials": []}
    for pair, first in enumerate(("control", "release", "release", "control"), start=1):
        for arm in (first, "release" if first == "control" else "control"):
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.monotonic()
            checked = json.loads(subprocess.check_output([bins[arm], "check", args.archive]))
            elapsed = time.monotonic() - start
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            assert checked["files_verified"] == 1480 and checked["recipes_verified"] == 415
            if arm == "control":
                assert checked["recipes_decoded"] == 1480
            result["trials"].append(dict(pair=pair, arm=arm, wall_s=elapsed,
                                         user_cpu_s=after.ru_utime-before.ru_utime,
                                         system_cpu_s=after.ru_stime-before.ru_stime, checked=checked))
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
