"""Count kernel work separately from untraced timing trials."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import runpy
import shlex
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
for name in ("baseline", "candidate", "scratch", "strace", "output"):
    parser.add_argument("--" + name, required=True, type=Path)
args = parser.parse_args()
benchmark = runpy.run_path(str(Path(__file__).resolve().parents[2] / "root_identity.py"))["benchmark"]
regular_files = 64
with tempfile.TemporaryDirectory(dir=args.scratch.resolve()) as tmp:
    directory = Path(tmp)
    wrappers = {}
    for arm in ("baseline", "candidate"):
        binary = getattr(args, arm).resolve()
        wrapper = directory / arm
        # Each isolated state name from root_identity identifies its arm, layout and pair.
        prefix = str(directory / f"{arm}.")
        wrapper.write_text("#!/bin/sh\nif [ \"$1\" = maintain ]; then\n"
                           + "exec " + shlex.join([str(args.strace.resolve()), "-qq", "-e",
                                                  "trace=ioctl", "-o"]) + " "
                           + shlex.quote(prefix) + '"${STRATA_HOME##*/}".log '
                           + shlex.quote(str(binary)) + ' "$@"\nfi\nexec '
                           + shlex.quote(str(binary)) + ' "$@"\n')
        wrapper.chmod(0o700)
        wrappers[arm] = wrapper
    result = benchmark(wrappers["baseline"], wrappers["candidate"], directory, 2, regular_files)
    result["binary_sha256"] = {arm: hashlib.sha256(getattr(args, arm).read_bytes()).hexdigest()
                               for arm in wrappers}
    for row in result["trials"]:
        arm, layout = row["arm"], row["layout"]
        log = directory / f"{arm}.{layout}-{row['pair']-1}-{arm}.log"
        counts = collections.Counter()
        for line in log.read_text().splitlines():
            for op, value in (("FS_IOC_FIEMAP", "extent_queries"), ("FIDEDUPERANGE", "dedupe_calls")):
                if op in line:
                    counts[value] += 1
        row["extent_queries"] = counts["extent_queries"]
        row["dedupe_calls"] = counts["dedupe_calls"]
        assert row["extent_queries"] == regular_files * (2 if layout == "shared" or arm == "baseline" else 1), row
        assert row["dedupe_calls"] == (0 if layout == "shared" else regular_files), row
        for metric in ("wall_ms", "user_ms", "system_ms"):
            del row[metric]
    with args.output.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")
