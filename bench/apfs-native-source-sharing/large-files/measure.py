"""Measure the cost of populating the Git staging tree on one private APFS disk per arm."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import tempfile
import time

import device_io as io


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_counters(root, sample):
    path = root / "counter-control"
    payload = random.Random(412).randbytes(1024 * 1024)
    begin = sample()
    with path.open("wb") as stream:
        fcntl.fcntl(stream, 48, 1)  # F_NOCACHE
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    io.flush(root, False)
    written = sample()
    with path.open("rb") as stream:
        fcntl.fcntl(stream, 48, 1)
        assert stream.read() == payload
    read = sample()
    deltas = dict(write=io.delta(begin, written), read=io.delta(written, read))
    assert deltas["write"]["write_bytes"] >= len(payload)
    assert deltas["read"]["read_bytes"] >= len(payload)
    path.unlink()
    return deltas


def cpu():
    value = resource.getrusage(resource.RUSAGE_CHILDREN)
    return value.ru_utime + value.ru_stime


def trial(args, bench, arm, base):
    with io.apfs(base, owners=True) as (root, _, sample):
        os.chown(root, -1, os.getegid())
        (root / ".metadata_never_index").touch()
        env = dict(HOME=str(base), PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                   LANG="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        source = root / "source"
        git = "/opt/homebrew/bin/git"
        subprocess.run([git, "clone", "-q", "--no-local", args.fixture, source], env=env, check=True)
        output = lambda *argv: subprocess.check_output([git, "-C", source, *argv], env=env)
        assert output("rev-parse", "HEAD^{tree}").decode().strip() == bench.TREE
        names = sorted(output("ls-files", "-z").split(b"\0")[:-1])
        sizes, modes = bench.content(source, names)
        initial = bench.stream(source, names)
        profile = root / "profile"
        stage = profile / "caches/worktree-checkouts/0000000000000000/.staging-12345678-1234-1234-1234-123456789abc"
        oracle = stage / "files"
        oracle.mkdir(parents=True)
        trace = base / "oracle.jsonl"
        env.update(APFS_PROBE_PROFILE=str(profile), APFS_PROBE_SOURCE=str(source),
                   APFS_PROBE_GIT=git, APFS_PROBE_SHARE="1", APFS_PROBE_TELEMETRY=str(trace),
                   GIT_INDEX_FILE=str(stage / "index"))
        binary = {"stock": git, "full": args.full, "large": args.large}[arm]
        counts = verify_counters(root, sample)
        io.flush(root, False)
        start_io = sample()
        start_cpu, start = cpu(), time.perf_counter()
        subprocess.run([binary, "-C", source, "--work-tree=" + str(oracle),
                        "read-tree", "--reset", "-u", bench.TREE], env=env, check=True)
        wall, child_cpu = time.perf_counter()-start, cpu()-start_cpu
        io.flush(root, False)
        consumed = io.delta(start_io, sample())
        assert bench.content(oracle, names) == (sizes, modes)
        cache = bench.stream(oracle, names)
        shared = bench.compare(cache, initial)
        assert shared == {"stock": 0, "full": 3343, "large": 230}[arm], (arm, shared)
        return dict(arm=arm, device_io=consumed, child_cpu_s=child_cpu, command_wall_s=wall,
                    content_and_modes_verified=True, clone_matches=shared,
                    private_payload_bytes=sum(entry[2] for entry in cache), counter_control=counts,
                    stage=json.loads(trace.read_text()) if trace.exists() else None)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("fixture", "full", "large", "scratch", "output", "runner"):
        p.add_argument("--"+name, type=Path, required=True)
    args = p.parse_args()
    spec = importlib.util.spec_from_file_location("apfs_source_trial", args.runner)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    result = dict(status="RUNNING", tree=bench.TREE, binaries={n:checksum(getattr(args,n))
                  for n in ("full","large")}, git=subprocess.check_output(
                  ["/opt/homebrew/bin/git","--version"],text=True).strip(), rows=[])
    for arm in ("stock", "full", "large", "large", "full", "stock"):
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix="staging-") as temporary:
            row = trial(args, bench, arm, Path(temporary).resolve())
        row["cleaned"] = not Path(temporary).exists()
        result["rows"].append(row)
        print(arm, row["device_io"], row["child_cpu_s"], flush=True)
        args.output.write_text(json.dumps(result, indent=2)+"\n")
    result["status"] = "COMPLETE"
    args.output.write_text(json.dumps(result, indent=2)+"\n")


if __name__ == "__main__":
    main()
