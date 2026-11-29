"""Run paired materialization checks for an isolated released sccache cache entry."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent


def main():
    entry = json.loads((HERE / "capture.json").read_text())
    binary = HERE / "target/release/sccache-reflink-qualification"
    runs = []
    for _ in range(3):
        with (tempfile.TemporaryDirectory(prefix="bench-", dir=HERE) as scratch,
              tempfile.TemporaryDirectory(prefix="scproof-", dir="/dev/shm") as other_fs):
            command = [binary, entry["key"], HERE / entry["archive_relative_path"],
                       entry["archive_sha256"], entry["compiler_filename"], entry["compiler_sha256"],
                       str(entry["output_bytes"]), format(entry["output_mode"], "o"), scratch, other_fs]
            done = subprocess.run(command, cwd=HERE, text=True, capture_output=True, timeout=120)
            if done.returncode:
                raise RuntimeError(done.stdout + done.stderr)
        timings = defaultdict(list)
        checks, fallbacks = [], []
        retained = None
        for line in done.stdout.splitlines():
            kind, name, *values = line.split("\t")
            if kind == "time":
                timings[name].append(float(values[0]))
            elif kind == "check":
                assert values == ["pass"]
                checks.append(name)
            elif kind == "retained":
                retained = {"logical_bytes": int(name), "st_blocks_bytes": int(values[0]),
                            "verity_tree_bytes": int(values[1]), "verity_descriptor_bytes": int(values[2])}
            elif kind == "fallback":
                fallbacks.append(name)
            else:
                raise ValueError(line)
        assert checks == ["shared_extents", "private_write_isolation", "unsupported_fallback",
                          "unsupported_population_fallback", "absent_fallback", "corrupt_fallback"]
        assert len(fallbacks) == 4
        assert retained and retained["logical_bytes"] == entry["output_bytes"]
        runs.append({"timings_ms": timings, "checks": checks, "fallbacks": fallbacks, "retained": retained})
    summary = {label: median(value for row in runs for value in row["timings_ms"][label])
               for label in runs[0]["timings_ms"]}
    object_sha = {**entry, "stats": {"hits": entry["stats"]["cache_hits"], "misses": entry["stats"]["cache_misses"]}}
    result = {"state": "complete", "median_ms": summary, "input": object_sha, "runs": runs,
              "adapter_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}
    (HERE / "results.json").write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
