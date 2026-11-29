"""Observe native Make across a timestamp-second boundary on one APFS volume."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def probe(root):
    env = dict(HOME=str(root), PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="C")
    seconds = 10**9
    source, binary = root / "main.c", root / "app"
    (root / "Makefile").write_text("app: main.c\n\t$(CC) $< -o $@\n")

    def cmd(*command):
        return subprocess.check_output(command, cwd=root, env=env, text=True).strip()

    def set_source(revision):
        source.write_text(f'#include <stdio.h>\nint main(void) {{ puts("{revision}"); }}\n')

    set_source("A")
    cmd("/usr/bin/make", "-s")
    assert cmd(binary) == "A"
    old_time = binary.stat().st_mtime_ns
    set_source("B")
    boundary = (old_time // seconds + 1) * seconds
    same_second = old_time + (boundary - old_time) // 2
    assert old_time < same_second < boundary
    result = dict(make=cmd("/usr/bin/make", "--version").splitlines()[0],
                  initial_binary_mtime_ns=old_time, observations=[])
    for target in (same_second, boundary):
        time.sleep(max(0, (target - time.time_ns()) / seconds))
        os.utime(source, ns=(target, target))
        assert source.stat().st_mtime_ns == target
        cmd("/usr/bin/make", "-s")
        result["observations"].append(dict(source_mtime_ns=target, binary_mtime_ns=binary.stat().st_mtime_ns,
                                           output=cmd(binary)))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve(), prefix="make-boundary-") as temp:
        print(json.dumps(probe(Path(temp)), indent=2))
