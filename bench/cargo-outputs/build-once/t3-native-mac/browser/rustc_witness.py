#!/opt/homebrew/bin/python3
import json
import os
from pathlib import Path
import subprocess
import sys
import time

args = sys.argv[1:]
is_compile = any(arg == "--emit" or arg.startswith("--emit=") for arg in args) and "--crate-name" in args
witness = Path(os.environ["WITNESS_DIR"]) / f"{os.getpid()}.json"
if is_compile:
    crate = args[args.index("--crate-name") + 1]
    start = time.time_ns()
    process = subprocess.Popen(args)
    event = {"crate":crate, "compiler_pid":process.pid,"start_ns":start}
    witness.write_text(json.dumps(event))
    status = process.wait()
    event.update(end_ns=time.time_ns(), returncode=status)
    witness.with_suffix(".tmp").write_text(json.dumps(event))
    witness.with_suffix(".tmp").replace(witness)
    sys.exit(status)
os.execvp(args[0], args)
