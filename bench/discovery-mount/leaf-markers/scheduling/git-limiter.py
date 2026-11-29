#!/usr/bin/python3
"""Run every Git process, optionally serializing source status and diff-index."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

args = sys.argv[1:]
git = os.environ["T3_SCHED_NATIVE_GIT"]
verb = next((arg for arg in args if arg in ("status", "diff-index")), None)
if verb is None or os.getcwd() != os.environ["T3_SCHED_SOURCE"]:
    os.execv(git, [git, *args])

requested = time.monotonic_ns()
with Path(os.environ["T3_SCHED_LOCK"]).open("a") as gate:
    lock = fcntl.LOCK_EX if os.environ["T3_SCHED_LIMIT"] == "serial" else fcntl.LOCK_SH
    fcntl.flock(gate, lock)
    acquired = time.monotonic_ns()
    child = subprocess.Popen([git, *args])
    status = child.wait()
    record = json.dumps(dict(pid=child.pid, command=verb, wait_ms=(acquired - requested) / 1e6, status=status))
    fd = os.open(os.environ["T3_SCHED_GATE_TRACE"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (record + "\n").encode())
    finally:
        os.close(fd)
raise SystemExit(status if status >= 0 else 128 - status)
