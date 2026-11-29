"""Independently verify the exhaustive leaf lookups without instrumenting I/O trials."""

import argparse
import collections
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def audit(arm, binary, tracer, filesystem):
    with tempfile.TemporaryDirectory(prefix=f"discovery-{arm}-", dir=filesystem) as tmp:
        root = Path(tmp)
        watch = root / "trees"
        state = root / "state"
        watch.mkdir()
        expected = {f"{bucket}/{leaf}/.git"
                    for bucket in range(16) for leaf in range(16)}
        for filename in expected:
            (watch / filename).parent.mkdir(parents=True)
        env = dict(HOME=str(root), STRATA_HOME=str(state), PATH="/usr/bin:/bin",
                   LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        subprocess.run([binary, "watch", watch], check=True, env=env, capture_output=True)
        recorded = []
        passes = 0
        leaf_lookups = collections.Counter()
        for passes in range(1, 80):
            logfile = root / "strace.txt"
            p = subprocess.run([tracer, "-f", "-yy", "-s", "400", "-e",
                                "trace=openat2,statx,newfstatat", "-o", logfile,
                                binary, "maintain"], env=env, check=True,
                               capture_output=True, timeout=30)
            assert not p.stdout and not p.stderr
            watch_expr = re.escape(str(watch))
            full = re.compile(rf'"{watch_expr}/(\d+/\d+/\.git)"')
            relative = re.compile(rf'<{watch_expr}/(\d+)>, "(\d+/\.git)"')
            for line in logfile.read_text().splitlines():
                match_full, match_relative = full.search(line), relative.search(line)
                if match_full or match_relative:
                    assert "ENOENT" in line, line
                    name = match_full[1] if match_full else "/".join(match_relative.groups())
                    leaf_lookups[name] += 1
                    recorded.append(line.replace(str(root), "$FIXTURE").replace(str(Path.cwd()), "$CWD"))
            cursor = json.loads((state / "discovery.json").read_text())["scans"][str(watch)]
            if "rescan_at" in cursor:
                assert list(cursor) == ["rescan_at"]
                break
        else:
            raise RuntimeError("audit did not complete")
        assert leaf_lookups == collections.Counter(expected), (arm, leaf_lookups)
    return dict(maintain_passes=passes, leaf_lookups=sum(leaf_lookups.values()),
                unique_leaves=len(leaf_lookups), binary_sha256=hashlib.sha256(
                    binary.read_bytes()).hexdigest()), recorded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "strace", "scratch", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", args.scratch],
                                 text=True).strip()
    assert fs == "btrfs"
    data = dict(filesystem=fs, kernel=os.uname().release, runs={})
    raw = []
    for arm in ("baseline", "candidate"):
        data["runs"][arm], trace = audit(arm, getattr(args, arm), args.strace, args.scratch)
        raw.extend([arm, *trace])
    args.output.write_text(json.dumps(data, indent=2) + "\n")
    args.output.with_suffix(".txt.gz").write_bytes(
        gzip.compress(("\n".join(raw) + "\n").encode(), mtime=0))


if __name__ == "__main__":
    main()
